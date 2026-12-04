import base64
import contextlib
import importlib.util
import io
import json
import re
import os
import struct
import subprocess
import sys
import tempfile
import types
import unittest
import xml.etree.ElementTree as ET
import zlib
from unittest import mock
from pathlib import Path


SCRIPT = Path(__file__).with_name("design_catalog.py")
SPEC = importlib.util.spec_from_file_location("design_catalog", SCRIPT)
DESIGN_CATALOG = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(DESIGN_CATALOG)
CATALOG = SCRIPT.parents[1] / "scripts" / "data" / "catalog.json"
MARKDOWN = SCRIPT.parents[1] / "references" / "toolchain-20-matrix.md"
TEMP_DIR_ROOT = Path(tempfile.gettempdir())


def run(*args, **kwargs):
    argv = [str(a) for a in args]
    env = kwargs.get("env")
    out_buf, err_buf = io.StringIO(), io.StringIO()
    env_ctx = mock.patch.dict(os.environ, env, clear=False) if env is not None else contextlib.nullcontext()
    with env_ctx, contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
        try:
            rc = DESIGN_CATALOG.main(argv)
        except SystemExit as exc:
            rc = exc.code if isinstance(exc.code, int) else (1 if exc.code else 0)
    return subprocess.CompletedProcess(
        args=[sys.executable, str(SCRIPT), *argv],
        returncode=int(rc or 0),
        stdout=out_buf.getvalue(),
        stderr=err_buf.getvalue(),
    )


class DesignCatalogTests(unittest.TestCase):
    def test_blog_builder_strata_precedence_and_safe_fallback(self):
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            blog = Path(directory) / 'blog'; (blog / 'demos').mkdir(parents=True)
            builder = blog / 'build_site.py'
            builder.write_text('from pathlib import Path\nPath("demos/index.html").write_text("BUILT-STRATA")\n', encoding='utf-8')
            hub = DESIGN_CATALOG._update_demos_hub(blog)
            self.assertEqual(hub.read_text(), 'BUILT-STRATA')
            builder.unlink(); hub.unlink()
            DESIGN_CATALOG._update_demos_hub(blog)
            self.assertIn('data-strata-brand="yellow"', hub.read_text())
            hub.write_text('KEEP-OLD-HUB', encoding='utf-8')
            builder.symlink_to(blog / 'missing-builder.py')
            DESIGN_CATALOG._update_demos_hub(blog)
            self.assertEqual(hub.read_text(), 'KEEP-OLD-HUB')
            builder.unlink()
            builder.write_text('raise SystemExit("builder failed")', encoding='utf-8')
            with self.assertRaises(subprocess.CalledProcessError):
                DESIGN_CATALOG._update_demos_hub(blog)

    def test_repository_schema_and_render(self):
        catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
        self.assertIsInstance(catalog, dict)
        self.assertEqual(len(catalog["tools"]), 25)
        self.assertEqual(len(catalog["patterns"]), 18)
        self.assertEqual(run("render", "--check").returncode, 0)
        smoke = subprocess.run([sys.executable, str(SCRIPT), "render", "--check"], text=True, capture_output=True)
        self.assertEqual(smoke.returncode, 0, smoke.stderr)
        self.assertIn("MP-010", run("search", "--query", "border-beam-ios").stdout)
        self.assertIn("T-023", run("search", "--query", "Lucide").stdout)

    def test_top_level_query_searches_catalog_and_vault_with_top_k(self):
        result = run("--query", "filter", "--top", "3", "--platform", "mobile")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["top"], 3)
        self.assertLessEqual(len(payload["matches"]), 3)
        self.assertTrue(all(item["source"] in {"catalog", "vault"} for item in payload["matches"]))

    def test_variant_summary_is_rendered_and_synthesized_in_chinese(self):
        manifest = {
            'goal': '摘要测试', 'round': 1, 'platform': 'web', 'mode': 'screen',
            'variants': [{'id': 'v01', 'p0': 'next-action', 'axis_y': 'accordion',
                          'archetype': 'VS-005', 'layout': 'hero-top',
                          'glass_geometry': 'wide'}],
        }
        cards = DESIGN_CATALOG.CHOOSER.cards_for(manifest)
        rendered = DESIGN_CATALOG.CHOOSER.card_html(cards[1])
        self.assertIn('variant-summary', rendered)
        self.assertIn('data-star="r1/v01"', rendered)
        self.assertIn('data-note="r1/v01"', rendered)
        self.assertIn('value="r1/v01"', rendered)
        self.assertEqual(rendered.count('variant-summary'), 1)
        self.assertRegex(cards[1]['summary'], r'[\\u4e00-\\u9fff]')
        self.assertGreaterEqual(len(cards[1]['summary']), 10)
        self.assertNotIn('Bento', cards[1]['summary'])

    def test_portal_gate_rejects_missing_short_and_duplicate_summaries(self):
        shell = '<nav class="gallery-breadcrumbs"><a href="/demos/">Demos</a></nav><p id="selection-telemetry"></p><button id="copy-summary"></button>'
        shell += '<input data-select><input data-star><textarea data-note></textarea>'
        article = lambda summary: f'<article class="variant-card" data-group="r1"><header>Header</header>{summary}<div class="device-bezel"></div></article>'
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            root = Path(directory)
            (root / 'index.html').write_text(shell + article('<p class="variant-summary">重复摘要内容</p>') + article('<p class="variant-summary">重复摘要内容</p>'), encoding='utf-8')
            errors = EVIDENCE.portal_errors(root)
            self.assertTrue(any('duplicate candidate' in error for error in errors))
            (root / 'index.html').write_text(shell + article('') , encoding='utf-8')
            self.assertTrue(any('correctly placed' in error for error in EVIDENCE.portal_errors(root)))
            (root / 'index.html').write_text(shell + article('<p class="variant-summary">This English summary is long enough</p>'), encoding='utf-8')
            self.assertTrue(any('Chinese text' in error for error in EVIDENCE.portal_errors(root)))

    def test_summary_wrappers_and_duplicate_fragments_are_plain_single_nodes(self):
        chooser = DESIGN_CATALOG.CHOOSER
        text = '围绕真实布局组织任务观察，保持选择路径清晰。'
        manifest = {'goal': 'summary', 'round': 1, 'platform': 'web', 'variants': []}
        for value in (text, f'<p class="variant-summary">{text}</p>',
                      f'<header><p class="variant-summary">{text}</p></header><p class="variant-summary">{text}</p>'):
            with self.subTest(value=value):
                variant = {'id': 'v01', 'summary': value}
                self.assertEqual(chooser._summary_for(manifest, variant), text)
                card = {'category': 'A', 'round': 1, 'id': 'v01', 'platform': 'web', 'pills': [],
                        'title': '真实标题', 'src': 'v01.html', 'reference': False, 'summary': value}
                html = chooser.card_html(card)
                surface = EVIDENCE.RenderedSurface(html)
                self.assertEqual(sum('variant-summary' in attrs.get('class', '').split() for _, attrs in surface.nodes), 1)
                self.assertIn(f'<p class="variant-summary">{text}</p>', html)
                self.assertNotIn('&lt;p', html)

    def test_portal_gate_behavior_and_composite_binding_mutations(self):
        chooser = DESIGN_CATALOG.CHOOSER
        manifests = [{'goal': 'gate', 'category': category, 'round': 2, 'platform': 'web', '_path': category,
                      'variants': [{'id': 'v01', 'title': title, 'summary': summary, 'p0': 'observe', 'axis_y': 'rail', 'archetype': 'declared'}]}
                     for category, title, summary in [('A', 'Alpha', '使用任务轨道展示真实观察，突出下一步决策。'),
                                                      ('B', 'Beta', '使用独立内容面板比较实际记录，保持备注归属。')]]
        html = chooser.render('gate', manifests, '', portal=True)
        mutations = [
            ('only one', html.replace('<p class="variant-summary">', '<p class="variant-summary">第二段真实摘要不应重复插入。</p><p class="variant-summary">', 1)),
            *[(label, html.replace(f'{attr}="A/v01{suffix}"', f'{attr}="{bad}{suffix}"', 1))
              for attr, suffix, label in [('data-star', '', 'data-star'), ('data-note', '', 'data-note'),
                                          ('value', '', 'select value'), ('aria-label', ' Notes', 'aria-label'),
                                          ('data-variant', '', 'data-variant')]
              for bad in ('v01', 'B/v01')],
            ('runtime', html.replace("return lines.join('\\n');", "return lines.join('\\n') + '\\nNOTES:\\nflattened';")),
            ('runtime', html.replace('const scoped = all.filter(s => s.category === category)', 'const scoped = all')),
            ('runtime', html.replace("return lines.join('\\n');", "const exports = lines; exports.push('NOTES:', 'flat'); return exports.join('\\n');")),
            *[(attr, html.replace(f'{attr}="A/v01"', attr, 1)) for attr in ('data-star', 'data-note')],
            ('runtime', html.replace('root, config.cards)', 'root)')),
            ('runtime', html.replace('const explicitCards = activeCards !== undefined', 'const explicitCards = false')),
            ('runtime', html.replace('const text = selectionSummary(config.goal, currentState(), root, config.cards)',
                                     "const text = (false ? selectionSummary(config.goal, currentState(), root, config.cards) : 'legacy flat summary')")),
        ]
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            root = Path(directory); index = root / 'index.html'
            index.write_text(html, encoding='utf-8')
            self.assertEqual(EVIDENCE.portal_errors(root), [])
            for label, mutated in mutations:
                with self.subTest(label=label, mutation=mutated[-250:]):
                    self.assertNotEqual(mutated, html)
                    index.write_text(mutated, encoding='utf-8')
                    self.assertTrue(any(label in error for error in EVIDENCE.portal_errors(root)), label)

    def test_hub_uses_manifest_inventory_for_exports_and_telemetry(self):
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            root = Path(directory)
            for category in ('A', 'B'):
                child = root / 'goal' / category; child.mkdir(parents=True)
                manifest = {'schema': 'design-gallery/v2', 'goal': 'goal', 'category': category, 'round': 2, 'platform': 'web',
                            'variants': [{'id': 'v01', 'title': category + ' title', 'p0': 'task', 'axis_y': 'rail', 'archetype': 'declared'}]}
                (child / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
            html = DESIGN_CATALOG.CHOOSER.render_demos_hub(root, '')
            config = json.loads(re.search(r'<script id="hub-config"[^>]*>(.*?)</script>', html, re.S).group(1))
            self.assertEqual([(c['category'], c['id']) for c in config[0]['cards']], [('A', 'v01'), ('B', 'v01')])
            self.assertTrue(all(not c['reference'] for c in config[0]['cards']))
            scripts = re.findall(r'<script>(.*?)</script>', html, re.S)
            probe = """const vm = require('node:vm'), assert = require('node:assert/strict');
const input = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const cards = input.config[0].cards, key = c => JSON.stringify([c.category,c.round,c.id]);
const state = Object.fromEntries(cards.map(c => [key(c), {...c,selected:true,starred:true,notes:c.category+' note'}]));
state.stale = {category:'B',round:4,id:'v04',selected:true,starred:true,notes:'STALE'};
const telemetry = {}, area = {}, events = {};
const context = {window:{addEventListener(){}},document:{getElementById:id=>id==='hub-config'?{textContent:JSON.stringify(input.config)}:id==='hub-summary-text'?area:null,querySelector:()=>telemetry,addEventListener:(k,fn)=>events[k]=fn},localStorage:{getItem:k=>k==='design-gallery:goal'?JSON.stringify(state):null,length:0},CSS:{escape:s=>s},navigator:{clipboard:{writeText:text=>context.copied=text}}};
vm.createContext(context); input.scripts.forEach(s=>vm.runInContext(s,context,{timeout:1000}));
assert.equal(telemetry.textContent,'已记录 2 条观察 · 2 个收藏 · 2 个选择');
context.event={target:{closest:()=>({dataset:{copyGoal:'goal'}})}}; context.click=events.click;
vm.runInContext('click(event)',context,{timeout:1000});
assert.match(context.copied,/A\\/v01 \\(A title\\): A note/); assert.match(context.copied,/B\\/v01 \\(B title\\): B note/);
assert.doesNotMatch(context.copied,/v04|STALE/);
input.config[0].cards=[]; input.scripts.forEach(s=>vm.runInContext(s,context,{timeout:1000}));
context.click=events.click; vm.runInContext('click(event)',context,{timeout:1000});
assert.equal(context.copied,'Goal: goal\\nSELECT: none\\nSTAR: none\\nNOTES: none');
assert.equal(telemetry.textContent,'已记录 0 条观察 · 0 个收藏 · 0 个选择');"""
            result = subprocess.run(['node', '-e', probe], input=json.dumps({'config': config, 'scripts': scripts}), text=True, capture_output=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_search_prompts(self):
        for query, expected in (
            ("揭角", "MP-001"),
            ("滑动确认", "MP-002"),
            ("拉绳", "MP-003"),
            ("图表联动筛选", "IP-001"),
            ("无结果恢复", "IP-004"),
        ):
            result = json.loads(run("search", "--query", query).stdout)
            self.assertTrue(result["has_duplicate"])
            self.assertEqual(result["matches"][0]["id"], expected)

    def test_duplicate_and_temp_add(self):
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            catalog = Path(directory) / "catalog.json"
            markdown = Path(directory) / "matrix.md"
            catalog.write_text(CATALOG.read_text(encoding="utf-8"), encoding="utf-8")
            markdown.write_text(MARKDOWN.read_text(encoding="utf-8"), encoding="utf-8")
            args = ["add-pattern", "--id", "MP-NEW", "--name", "卡片揭角", "--category",
                    "gesture-physical", "--platforms", "web,mobile,shared", "--surface-modes", "Operate",
                    "--motion-tier", "M2", "--source-prompt-zh", "卡片揭角", "--canonical-prompt",
                    "Peel a card corner.", "--state-machine", "idle -> drag -> settle", "--web-impl",
                    "Motion", "--mobile-impl", "SwiftUI", "--guardrails", "Reduce Motion", "--catalog",
                    str(catalog), "--markdown", str(markdown)]
            self.assertEqual(run(*args).returncode, 2)
            args[4] = "全新拖拽反馈"
            self.assertEqual(run(*args).returncode, 0)
            ip_args = [
                "add-pattern", "--id", "IP-NEW", "--name", "卡片联动统计", "--category",
                "data-linkage", "--platforms", "web,mobile,shared", "--surface-modes", "Operate,Read",
                "--motion-tier", "M1", "--source-prompt-zh", "点卡片后联动统计",
                "--canonical-prompt", "Click a card to update linked metrics.",
                "--state-machine", "idle -> select -> sync", "--web-impl", "shared state",
                "--mobile-impl", "SwiftUI", "--guardrails", "derived metrics", "--catalog",
                str(catalog), "--markdown", str(markdown),
            ]
            self.assertEqual(run(*ip_args).returncode, 0)
            self.assertIn("MP-NEW", markdown.read_text(encoding="utf-8"))
            self.assertIn("IP-NEW", markdown.read_text(encoding="utf-8"))

    def test_new_categories_and_prefix_validation(self):
        catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
        self.assertEqual(
            {item["category"] for item in catalog["patterns"] if item["id"].startswith("IP-")},
            {"data-linkage", "filter-sort-recovery", "master-detail-flow", "layout-craft"},
        )
        self.assertTrue(all(item["id"].startswith(("MP-", "IP-")) for item in catalog["patterns"]))

    def test_usage_and_recommendation(self):
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            catalog = Path(directory) / "catalog.json"
            markdown = Path(directory) / "matrix.md"
            catalog.write_text(CATALOG.read_text(encoding="utf-8"), encoding="utf-8")
            markdown.write_text(MARKDOWN.read_text(encoding="utf-8"), encoding="utf-8")
            common = ["--catalog", str(catalog), "--markdown", str(markdown)]
            self.assertEqual(run("record-use", "--id", "IP-001", "--context", "test",
                                 "--rating", "liked", *common).returncode, 0)
            self.assertEqual(run("record-use", "--id", "MP-002", "--context", "test",
                                 "--rating", "disliked", *common).returncode, 0)
            result = json.loads(run("recommend", "--kind", "pattern", *common).stdout)
            ids = [item["id"] for item in result["recommendations"]]
            self.assertEqual(ids[0], "IP-001")
            self.assertNotIn("MP-002", ids)


EVIDENCE_SPEC = importlib.util.spec_from_file_location('round2_evidence', SCRIPT.parents[2] / 'my-designer/scripts/design_evidence.py')
EVIDENCE = importlib.util.module_from_spec(EVIDENCE_SPEC)
EVIDENCE_SPEC.loader.exec_module(EVIDENCE)
EVIDENCE.catalog = lambda: DESIGN_CATALOG

_REAL_SUBPROCESS_RUN = subprocess.run
_VERIFY_RUNTIME_CACHE = {}


def _cached_evidence_subprocess_run(cmd, *args, **kwargs):
    if isinstance(cmd, (list, tuple)) and len(cmd) >= 3 and cmd[-1] == '--verify-runtime':
        key = (tuple(str(c) for c in cmd), kwargs.get('input'))
        cached = _VERIFY_RUNTIME_CACHE.get(key)
        if cached is not None:
            return cached
        res = _REAL_SUBPROCESS_RUN(cmd, *args, **kwargs)
        _VERIFY_RUNTIME_CACHE[key] = res
        return res
    return _REAL_SUBPROCESS_RUN(cmd, *args, **kwargs)


EVIDENCE.subprocess = types.SimpleNamespace(
    run=_cached_evidence_subprocess_run,
    TimeoutExpired=subprocess.TimeoutExpired,
    CalledProcessError=subprocess.CalledProcessError,
)


def _inprocess_gallery_gate(gallery, platform='mobile'):
    root = Path(gallery)
    norm_plat = 'desktop' if platform == 'macos' else platform
    errors, details = [], []
    manifest_path = root / 'manifest.json'
    try:
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        manifest = None
    if not isinstance(manifest, dict):
        errors.append('missing or malformed manifest.json')
    else:
        if manifest.get('platform') != norm_plat:
            errors.append('manifest platform does not match gate platform')
        found, details = EVIDENCE.gallery_errors(root, manifest)
        errors.extend(found)
    payload = {
        'ok': not errors,
        'platform': norm_plat,
        'stage': 'gallery',
        'status': 'PASS' if not errors else 'REJECT_REVISE',
        'errors': errors,
        'evidence': details,
    }
    return subprocess.CompletedProcess(
        args=['verify_design_cases.py', 'jev-gate', '--platform', norm_plat, '--stage', 'gallery', '--gallery-dir', str(root), '--no-jev'],
        returncode=0 if not errors else 1,
        stdout=json.dumps(payload, ensure_ascii=False, indent=2) + '\n',
        stderr='',
    )


def minimal_schemes(sheet=False):
    schemes = DESIGN_CATALOG.NAVIGATION.starter_schemes('Recorder')
    for scheme in schemes:
        if sheet:
            scheme['screens'] = [scheme['screens'][0], scheme['screens'][2]]
            scheme['screens'][0]['actions'][0].pop('transition')
            scheme['architecture']['destinations'] = ['capture']
        else:
            scheme['screens'].pop()
            scheme['architecture']['sheet'] = None
            if scheme['architecture']['kind'] != 'stack':
                scheme['screens'][0]['actions'][0]['transition']['type'] = 'switchTab'
    return schemes


class AppNavigationGraphTests(unittest.TestCase):
    def test_initial_history_ownership_edges_overlays_and_canonical_walk(self):
        import copy
        navigation = DESIGN_CATALOG.NAVIGATION
        scheme = navigation.starter_schemes()[0]
        scheme['screens'].insert(1, {'id': 'detail', 'name': 'Detail', 'actions': []})
        scheme['screens'][0]['actions'][0]['transition']['to'] = 'detail'
        scheme['architecture']['initial_state'] = {'active_screen': 'detail', 'history': ['capture']}
        normalized = navigation.validate_scheme(scheme, 1, 'Recorder')
        self.assertEqual(normalized['architecture']['initial_state']['active_screen'], 'detail')
        for invalid, state in (
            ('ordered pushScreen', {'active_screen': 'todo', 'history': ['capture']}),
            ('visible destination', {'active_screen': 'detail', 'history': []}),
            ('visible destination', {'active_screen': 'todo', 'history': ['detail']}),
            ('active_screen', {'active_screen': 'capture', 'history': ['capture']}),
            ('architecture.sheet', {'overlay': 'settings'}),
            ('togglePopover', {'overlay': 'organize'}),
            ('open together', {'overlay': 'settings', 'overflow_open': True}),
        ):
            bad = copy.deepcopy(scheme)
            bad['architecture']['initial_state'] = state
            if invalid == 'architecture.sheet': bad['architecture']['sheet'] = None
            if invalid == 'togglePopover':
                bad['screens'].extend([{'id': 'organize', 'role': 'popover', 'actions': []},
                                       {'id': 'detached', 'actions': [], 'transitions': [{'type': 'togglePopover', 'to': 'organize'}]}])
            if invalid == 'open together':
                bad['architecture']['overflow'] = [{'screen': 'capture', 'action': 0}]
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, invalid):
                navigation.validate_scheme(bad, 1, 'Recorder')
        scheme['screens'].extend([
            {'id': 'primary-owner', 'actions': [{'label': 'Commit', 'frequency': 'P0'}]},
            {'id': 'organize', 'role': 'popover', 'actions': []},
            {'id': 'other-popover', 'role': 'popover', 'actions': []},
        ])
        scheme['architecture']['primary'] = {'screen': 'primary-owner', 'action': 0}
        scheme['screens'][1]['transitions'] = [{'type': 'togglePopover', 'to': 'organize'}, {'type': 'togglePopover', 'to': 'other-popover'}]
        scheme['architecture']['initial_state']['overlay'] = 'organize'
        normalized = navigation.validate_scheme(scheme, 1, 'Recorder')
        expected = (navigation.architecture_signature(normalized), navigation.initial_state_signature(normalized))
        ids = {p['id']: f'renamed-{i}' for i, p in enumerate(scheme['screens'])}
        def rename(value):
            if isinstance(value, dict): return {k: rename(v) for k, v in value.items()}
            if isinstance(value, list): return [rename(v) for v in value]
            return ids.get(value, value) if isinstance(value, str) else value
        renamed = rename(copy.deepcopy(scheme)); renamed['screens'].reverse()
        actual = navigation.validate_scheme(renamed, 1, 'Recorder')
        self.assertEqual((navigation.architecture_signature(actual), navigation.initial_state_signature(actual)), expected)
        scheme['architecture']['initial_state']['overlay'] = 'other-popover'
        other = navigation.validate_scheme(scheme, 1, 'Recorder')
        self.assertNotEqual(navigation.initial_state_signature(other), expected[1])
        # Primary owner is a chrome seed even when it is not a destination.
        self.assertEqual(navigation.initial_state_signature(normalized)[2][1], 5)

    def test_automatic_collision_resolution_respects_available_capabilities(self):
        navigation = DESIGN_CATALOG.NAVIGATION
        for sheet in (False, True):
            schemes = minimal_schemes(sheet)
            if not sheet:
                # Stack uses destination switching; another declared journey supplies
                # the fourth observable state through a real push path.
                schemes[0]['screens'][0]['actions'][0]['transition']['type'] = 'switchTab'
                schemes[1]['screens'][0]['actions'][0]['transition']['type'] = 'pushScreen'
            normalized = navigation.load_schemes(types.SimpleNamespace(app_flows_json=json.dumps(schemes)))
            self.assertEqual(len({navigation.initial_state_signature(s) for s in normalized}), 4)
            self.assertTrue(all(len(s['screens']) == 2 for s in normalized))
        schemes = minimal_schemes(False)
        for scheme in schemes:
            scheme['screens'][0]['actions'][0]['transition']['type'] = 'switchTab'
        with self.assertRaisesRegex(ValueError, 'insufficient.*four distinct'):
            navigation.load_schemes(types.SimpleNamespace(app_flows_json=json.dumps(schemes)))
        for scheme in schemes:
            scheme['architecture']['collapse_title'] = False
            scheme['screens'][0]['actions'][0].pop('transition')
        with self.assertRaisesRegex(ValueError, 'insufficient.*four distinct'):
            navigation.load_schemes(types.SimpleNamespace(app_flows_json=json.dumps(schemes)))

    def test_screen_declaration_order_and_renaming_do_not_create_architectures(self):
        import copy
        import itertools
        navigation = DESIGN_CATALOG.NAVIGATION
        original = navigation.starter_schemes('Voice notes')[0]
        original['screens'].append({'id': 'unused', 'name': 'Unused', 'actions': []})
        expected = navigation.architecture_signature(navigation.validate_scheme(original, 1, 'Voice notes'))
        clones = []
        for order in itertools.permutations(range(len(original['screens']))):
            scheme = copy.deepcopy(original)
            scheme['screens'] = [scheme['screens'][i] for i in order]
            ids = {p['id']: 'renamed-' + p['id'] for p in scheme['screens']}
            def rename(value):
                if isinstance(value, dict): return {k: rename(v) for k, v in value.items()}
                if isinstance(value, list): return [rename(v) for v in value]
                return ids.get(value, value) if isinstance(value, str) else value
            scheme = rename(scheme)
            self.assertEqual(navigation.architecture_signature(navigation.validate_scheme(scheme, 1, 'Voice notes')), expected)
            if len(clones) < 4: clones.append(scheme)
        with self.assertRaisesRegex(ValueError, 'four operative architectures must differ'):
            DESIGN_CATALOG._load_app_flows(types.SimpleNamespace(app_flows_json=json.dumps({'schemes': clones})))
        for change in ('destination-order', 'action-order', 'operation'):
            scheme = copy.deepcopy(original)
            if change == 'destination-order': scheme['architecture']['destinations'].reverse()
            elif change == 'action-order':
                scheme['screens'][0]['actions'].append({'label': 'Capture directly', 'frequency': 'P0', 'commit': 'captured'})
                before = navigation.architecture_signature(navigation.validate_scheme(scheme, 1, 'Voice notes'))
                scheme['screens'][0]['actions'].reverse()
            else: scheme['screens'][0]['actions'][0]['transition']['type'] = 'switchTab'
            with self.subTest(change=change):
                self.assertNotEqual(navigation.architecture_signature(navigation.validate_scheme(scheme, 1, 'Voice notes')), before if change == 'action-order' else expected)

    def test_custom_architecture_is_required_not_inferred_from_names(self):
        schemes = DESIGN_CATALOG.NAVIGATION.starter_schemes('Voice notes')
        for i, scheme in enumerate(schemes):
            scheme['navigation_model'] = 'bespoke-journey-%d' % i
        args = types.SimpleNamespace(app_flows_json=json.dumps({'schemes': schemes}), app_context='', app_screens='')
        self.assertEqual(len(DESIGN_CATALOG._load_app_flows(args)), 4)
        for invalid in ('missing', 'empty', 'unknown', 'same-chrome', 'renamed-graph'):
            data = json.loads(args.app_flows_json)
            if invalid == 'missing': data['schemes'][0].pop('architecture')
            elif invalid == 'empty': data['schemes'][0]['navigation_model'] = ''
            elif invalid == 'unknown': data['schemes'][0]['architecture']['kind'] = 'unimplemented'
            else:
                for i, scheme in enumerate(data['schemes']):
                    scheme['architecture']['kind'] = 'tabs'
                    if invalid == 'renamed-graph':
                        ids = {p['id']: 'renamed%d-%s' % (i, p['id']) for p in scheme['screens']}
                        def rename(value):
                            if isinstance(value, dict): return {k: rename(v) for k, v in value.items()}
                            if isinstance(value, list): return [rename(v) for v in value]
                            return ids.get(value, value) if isinstance(value, str) else value
                        data['schemes'][i] = rename(scheme)
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                DESIGN_CATALOG._load_app_flows(types.SimpleNamespace(app_flows_json=json.dumps(data)))
        # Four app-tailored graph hypotheses can share a chrome primitive; labels
        # do not force the four starter kinds, but the actual operations must vary.
        tailored = DESIGN_CATALOG.NAVIGATION.starter_schemes('Voice notes')
        for i, scheme in enumerate(tailored):
            scheme['architecture']['kind'] = 'stack'
            action = scheme['screens'][0]['actions'][0]
            if i == 1: action['transition'] = {'type': 'switchTab', 'to': 'todo'}
            if i == 2: action['transition'] = {'type': 'toggleSheet', 'to': 'settings'}
            if i == 3: action.pop('transition'); action['commit'] = 'captured'
            states = [
                {'active_screen': 'todo', 'history': ['capture'], 'overlay': None, 'detent': None, 'overflow_open': False, 'title_collapsed': False},
                {'active_screen': 'capture', 'history': [], 'overlay': 'settings', 'detent': 'large', 'overflow_open': False, 'title_collapsed': False},
                {'active_screen': 'capture', 'history': [], 'overlay': 'settings', 'detent': 'medium', 'overflow_open': False, 'title_collapsed': False},
                {'active_screen': 'capture', 'history': [], 'overlay': None, 'detent': None, 'overflow_open': False, 'title_collapsed': True},
            ]
            scheme['architecture']['initial_state'] = states[i]
        self.assertEqual(len(DESIGN_CATALOG._load_app_flows(types.SimpleNamespace(app_flows_json=json.dumps({'schemes': tailored})))), 4)

    def test_minimal_real_screens_have_four_distinct_initial_states(self):
        navigation = DESIGN_CATALOG.NAVIGATION
        schemes = navigation.starter_schemes('Recorder')
        normalized = [navigation.validate_scheme(scheme, i, 'Recorder') for i, scheme in enumerate(schemes, 1)]
        self.assertEqual({len(s['screens']) for s in normalized}, {3})
        signatures = {(s['architecture']['initial_state']['active_screen'],
                       tuple(s['architecture']['initial_state']['history']),
                       s['architecture']['initial_state']['overlay'],
                       s['architecture']['initial_state']['title_collapsed']) for s in normalized}
        self.assertEqual(len(signatures), 4)
        self.assertTrue(all('review' not in {p['id'] for p in s['screens']} for s in normalized))

    def test_four_closed_root_states_are_rejected_and_collapse_capability_is_enforced(self):
        import copy
        navigation = DESIGN_CATALOG.NAVIGATION
        schemes = copy.deepcopy(navigation.starter_schemes('Recorder'))
        for scheme in schemes:
            scheme['architecture']['initial_state'] = {'active_screen': 'capture', 'history': [], 'overlay': None,
                                                        'detent': None, 'overflow_open': False, 'title_collapsed': False}
        with self.assertRaisesRegex(ValueError, 'closed root baseline'):
            DESIGN_CATALOG._load_app_flows(types.SimpleNamespace(app_flows_json=json.dumps({'schemes': schemes})))
        scheme = copy.deepcopy(navigation.starter_schemes('Recorder')[2])
        scheme['architecture']['collapse_title'] = False
        scheme['architecture']['initial_state'] = {'active_screen': 'todo', 'history': [], 'overlay': None,
                                                    'detent': None, 'overflow_open': False, 'title_collapsed': True}
        with self.assertRaisesRegex(ValueError, 'collapse_title'):
            navigation.validate_scheme(scheme, 3, 'Recorder')

    def test_two_screen_single_destination_passes_every_kind(self):
        navigation = DESIGN_CATALOG.NAVIGATION
        for kind in ('stack', 'tabs', 'lens', 'deck'):
            scheme = {'title': 'Recorder', 'navigation_model': kind, 'screens': [
                {'id': 'recorder', 'name': 'Recorder', 'actions': [{'label': 'Record', 'frequency': 'P0'}]},
                {'id': 'settings', 'name': 'Settings', 'role': 'sheet', 'actions': [{'label': 'Save', 'frequency': 'P1'}]}],
                'architecture': {'kind': kind, 'root': 'recorder', 'destinations': ['recorder'],
                                 'primary': {'screen': 'recorder', 'action': 0}, 'sheet': 'settings', 'overflow': []}}
            normalized = navigation.validate_scheme(scheme, 1, 'Recorder')
            self.assertEqual(normalized['architecture']['initial_state']['overlay'], 'settings' if kind in {'stack', 'tabs', 'deck'} else None)


class AppNavigationBehaviorTests(unittest.TestCase):
    def test_two_screen_sets_scaffold_gate_and_reject_one_closed_candidate(self):
        import copy
        navigation = DESIGN_CATALOG.NAVIGATION
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            for sheet in (False, True):
                result = run('scaffold-gallery', '--goal', f'minimal-{sheet}', '--round', '1', '--platform', 'mobile', '--mode', 'app-nav',
                             '--app-flows-json', json.dumps(minimal_schemes(sheet)), '--no-blog-mount', env=dict(os.environ, HOME=directory))
                self.assertEqual(result.returncode, 0, result.stderr)
                gallery = Path(json.loads(result.stdout)['gallery'])
                manifest = json.loads((gallery / 'manifest.json').read_text())
                self.assertEqual(self.gate(gallery).returncode, 0)
                self.assertEqual(len({navigation.initial_state_signature(s) for s in manifest['schemes']}), 4)
                batch_items = []
                for scheme in manifest['schemes']:
                    state = scheme['architecture']['initial_state']
                    batch_items.append((gallery / (scheme['id'] + '.html'), f'''const n=window.navigationDemo;
assert.equal(n.currentScreen(),{state['active_screen']!r});assert.equal(n.state.titleCollapsed,{json.dumps(state['title_collapsed'])});
assert.equal(document.getElementById('sheet').hidden,{json.dumps(state['overlay'] is None)});
assert.equal(document.getElementById('screen').hasAttribute('inert'),{json.dumps(state['overlay'] is not None)});
assert.equal(document.getElementById('overflow-menu').hidden,true);
''' + (f"assert.equal(document.getElementById('sheet').dataset.detent,{state['detent']!r});" if state['overlay'] else '')))
                self.node_batch(batch_items)
                bad = copy.deepcopy(manifest)
                bad['schemes'][0]['architecture']['initial_state'] = {'active_screen': 'capture', 'history': [], 'overlay': None, 'detent': None, 'overflow_open': False, 'title_collapsed': False}
                self.assertTrue(any('closed root baseline' in e for e in EVIDENCE.gallery_errors(gallery, bad)[0]))
                with self.assertRaisesRegex(ValueError, 'closed root baseline'):
                    navigation.load_schemes(types.SimpleNamespace(app_flows_json=json.dumps(bad['schemes'])))

    def test_prompt_bodies_same_kind_scaffold_and_inner_morphology_gate(self):
        import itertools
        prompts = DESIGN_CATALOG.PROMPTS
        self.assertEqual(prompts._paragraphs('# Heading\nA substantive body without a separating blank line.'), {'A substantive body without a separating blank line.'})
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            for mode in ('screen', 'app-nav'):
                options = []
                if mode == 'app-nav':
                    schemes = DESIGN_CATALOG.NAVIGATION.starter_schemes()
                    for i, scheme in enumerate(schemes):
                        scheme['architecture']['kind'] = 'stack'
                        if i == 1: scheme['screens'][0]['actions'][0]['transition']['type'] = 'switchTab'
                        if i == 2: scheme['screens'][0]['actions'][0]['transition'] = {'type': 'toggleSheet', 'to': 'settings'}
                        if i == 3: scheme['screens'][0]['actions'][0] = {'label': 'Start capture', 'frequency': 'P0', 'commit': 'captured'}
                    options = ['--app-flows-json', json.dumps(schemes)]
                result = run('scaffold-gallery', '--goal', f'prose-{mode}', '--round', '1', '--platform', 'mobile', '--mode', mode,
                             *(['--count', '10'] if mode == 'screen' else []), '--no-blog-mount', *options, env=dict(os.environ, HOME=directory))
                self.assertEqual(result.returncode, 0, result.stderr)
                gallery = Path(json.loads(result.stdout)['gallery'])
                manifest = json.loads((gallery / 'manifest.json').read_text())
                self.assertEqual(self.gate(gallery).returncode, 0)
                bodies = []
                for v in manifest['variants']:
                    text = (gallery / v['prompt_file']).read_text()
                    text = re.sub(r'\b(?:app|v)\d{2}\b|\d+(?:\.\d+)?', '', text)
                    paragraphs = prompts._paragraphs(text)
                    self.assertGreaterEqual(len(paragraphs), 8)
                    self.assertEqual(paragraphs, EVIDENCE._prompt_paragraphs(text))
                    bodies.append(paragraphs)
                self.assertTrue(all(prompts._overlap_ratio(a, b) <= .2 for a, b in itertools.combinations(bodies, 2)))
                if mode == 'screen':
                    structures = [EVIDENCE.topology_signature((gallery / (v['id'] + '.html')).read_text())[1] for v in manifest['variants']]
                    self.assertEqual(len(set(structures)), 10)
                    page = gallery / 'v02.html'; original = page.read_text()
                    morphology = '<ol class="timeline-rail"><li>Captured</li><li>Reviewed</li><li>Ready</li></ol>'
                    for replacement in ('<div class="cosmetic"><article>Signal</article><article>Next step</article></div>',
                                        '<ol class="timeline-rail"><li>Captured<li>Reviewed<li>Ready</ol>'):
                        page.write_text(original.replace(morphology, replacement))
                        self.assertTrue(any('topology' in e for e in EVIDENCE.gallery_errors(gallery, manifest)[0]))
                    page.write_text(original)
                    # Parentage, not a flattened tag list, is part of morphology.
                    frame = '<main class="topology-bento-grid"><section class="content">{}</section></main>'
                    a = EVIDENCE.topology_signature(frame.format('<div><article></article><article></article></div>'))[1]
                    b = EVIDENCE.topology_signature(frame.format('<div><article><article></article></article></div>'))[1]
                    self.assertNotEqual(a, b)

    def test_inner_morphology_clones_and_swaps_fail_independently_of_wrapper(self):
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            result = run('scaffold-gallery', '--goal', 'morphology', '--round', '1', '--platform', 'mobile', '--count', '10', '--no-blog-mount', env=dict(os.environ, HOME=directory))
            self.assertEqual(result.returncode, 0, result.stderr)
            gallery = Path(json.loads(result.stdout)['gallery']); manifest = json.loads((gallery / 'manifest.json').read_text())
            self.assertEqual(EVIDENCE.gallery_errors(gallery, manifest)[0], [])
            a, b = gallery / 'v01.html', gallery / 'v02.html'; first, second = a.read_text(), b.read_text()
            grid = '<div class="bento-grid"><article>Signal</article><article>Next step</article></div>'
            rail = '<ol class="timeline-rail"><li>Captured</li><li>Reviewed</li><li>Ready</li></ol>'
            for swapped in (False, True):
                a.write_text(first.replace(grid, rail) if swapped else first)
                b.write_text(second.replace(rail, grid))
                errors = EVIDENCE.gallery_errors(gallery, manifest)[0]
                self.assertTrue(any('topology' in e for e in errors), errors)
                self.assertIn('topology-bento-grid', a.read_text()); self.assertIn('topology-timeline-rail', b.read_text())

    def test_initial_nonroot_destination_owns_pushed_content_history(self):
        scheme = DESIGN_CATALOG.NAVIGATION.starter_schemes()[1]
        scheme['screens'].append({'id': 'detail', 'name': 'Detail', 'actions': []})
        scheme['screens'][1]['actions'][0]['transition'] = {'type': 'pushScreen', 'to': 'detail'}
        scheme['architecture']['initial_state'] = {'active_screen': 'detail', 'history': ['todo']}
        normalized = DESIGN_CATALOG.NAVIGATION.validate_scheme(scheme, 1, 'Recorder')
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            page = Path(directory) / 'app01.html'; page.write_text(DESIGN_CATALOG._app_nav_html(normalized, 1, 'mobile'))
            self.node(page, '''const n=window.navigationDemo;assert.equal(n.state.activeTab,'todo');assert.equal(n.currentScreen(),'detail');
assert.equal(n.state.tabs.todo.history.join(','),'todo');assert.equal(n.state.tabs.capture.history.length,0);
document.getElementById('back').click();assert.equal(n.currentScreen(),'todo');assert.equal(n.state.tabs.todo.history.length,0);
document.querySelector('.tab[data-screen="capture"]').click();assert.equal(n.currentScreen(),'capture');''')

    def test_rendered_current_copy_is_block_and_clause_local(self):
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            root = Path(directory); page = root / 'current.html'
            invalid = ['<p>No items yet</p><button>Run Now · 模拟</button>',
                       '<p>严禁使用模拟状态；现在显示演示数据</p>', '<p>Do not use mock data, but synthetic results are shown.</p>',
                       '<p><span>演示</span><span>数据</span></p>', '<p>mock <em>data</em></p>',
                       '<input type="button" value="确认模拟"><p>Saved</p>', '<button aria-label="示意">Run</button>',
                       '<select><option value="error">Error policy</option></select>']
            for text in invalid:
                with self.subTest(text=text):
                    page.write_text(text)
                    self.assertTrue(EVIDENCE.rendered_gallery_errors(root))
            valid = '<!-- 模拟 --><script>mock data</script><style>.note{--label:"synthetic"}</style><div data-note="演示数据"><p>No items yet</p><p>严禁使用演示数据或模拟状态</p><p>Do not use mock data.</p><p>mock</p><p>data</p><input value="Saved"><select aria-label="Error policy"><option value="ready-to-ship">Production release</option></select></div>'
            page.write_text(valid)
            self.assertEqual(EVIDENCE.rendered_gallery_errors(root), [])

    def gate(self, gallery):
        return _inprocess_gallery_gate(gallery, platform='mobile')

    def node(self, page, assertions):
        result = subprocess.run(['node', str(SCRIPT.with_name('navigation_dom_harness.js'))],
                                input=json.dumps({'html': page.read_text(), 'assertions': assertions}), text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)['ok'])

    def node_batch(self, items):
        payload = {'batch': [{'html': page.read_text(), 'assertions': assertions} for page, assertions in items]}
        result = subprocess.run(['node', str(SCRIPT.with_name('navigation_dom_harness.js'))],
                                input=json.dumps(payload), text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)['ok'])

    def test_four_showcase_pages_and_current_boot_expected_first_dom_state(self):
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            schemes = DESIGN_CATALOG.NAVIGATION.starter_schemes()
            for scheme in schemes:
                scheme['screens'][0]['actions'].append({'label': 'Archive', 'frequency': 'P3', 'commit': 'archived'})
                scheme['architecture']['overflow'] = [{'screen': 'capture', 'action': 1}]
            result = run('scaffold-gallery', '--goal', 'initial-dom', '--round', '1', '--platform', 'mobile', '--mode', 'app-nav',
                         '--app-flows-json', json.dumps(schemes), '--no-blog-mount', env=dict(os.environ, HOME=directory))
            self.assertEqual(result.returncode, 0, result.stderr)
            gallery = Path(json.loads(result.stdout)['gallery'])
            expected = [('todo', 'capture', 'false'), ('todo', '', 'false'), ('todo', '', 'true'), ('capture', '', 'true'), ('capture', '', 'false')]
            batch_items = []
            for i, (screen, history, collapsed) in enumerate(expected, 1):
                page = gallery / f'app{i:02d}.html' if i < 5 else gallery / 'current.html'
                assertions = f'''const n=window.navigationDemo;assert.equal(n.currentScreen(),{screen!r});assert.equal(document.querySelector('.app').dataset.initialScreen,{screen!r});assert.equal(document.querySelector('.app').classList.contains('title-collapsed'),{collapsed});'''
                assertions += f'''assert.equal(document.getElementById('sheet').hidden,{str(i != 4).lower()});
assert.equal(document.getElementById('screen').hasAttribute('inert'),{str(i == 4).lower()});
assert.equal(document.getElementById('overflow-menu').hidden,{str(i != 3).lower()});
'''
                if i == 4:
                    assertions += "assert.equal(document.getElementById('sheet').dataset.detent,'medium');assert.equal(document.getElementById('sheet').dataset.screen,'settings');document.getElementById('close-sheet').click();assert.equal(document.getElementById('sheet').hidden,true);assert.equal(document.getElementById('screen').hasAttribute('inert'),false);"
                if i == 3:
                    assertions += "document.getElementById('overflow').click();assert.equal(document.getElementById('overflow-menu').hidden,true);"
                if history:
                    assertions += f"assert.equal(n.state.tabs.capture.history[0],{history!r});assert.equal(document.getElementById('back').disabled,false);document.getElementById('back').click();assert.equal(n.currentScreen(),'capture');assert.equal(n.state.tabs.capture.history.length,0);"
                batch_items.append((page, assertions))
            self.node_batch(batch_items)

    def test_bespoke_runtime_primary_commit_all_surfaces_and_tab_owned_history(self):
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            schemes = DESIGN_CATALOG.NAVIGATION.starter_schemes('Voice notes')
            for i, scheme in enumerate(schemes):
                scheme['navigation_model'] = 'capture-hypothesis-%d' % i
                scheme['screens'][0]['actions'].extend([
                    {'label': 'Recording options', 'frequency': 'P2', 'commit': 'configured'},
                    {'label': 'Archive note', 'frequency': 'P3', 'commit': 'archived'}])
                scheme['architecture']['overflow'].append({'screen': 'capture', 'action': 2})
                scheme['screens'].append({'id': 'organize', 'name': 'Organize notes', 'role': 'popover',
                    'p0_summary': 'Change the note collection', 'actions': [{'label': 'Organize', 'frequency': 'P3', 'commit': 'organized', 'transition': {'type': 'dismissOverlay'}}]})
                scheme['screens'][2].setdefault('transitions', []).append({'type': 'togglePopover', 'to': 'organize'})
            result = run('scaffold-gallery', '--goal', 'runtime', '--round', '1', '--platform', 'mobile', '--mode', 'app-nav',
                         '--app-flows-json', json.dumps({'app_context': 'Voice capture', 'schemes': schemes}),
                         '--session-anti-patterns', '["no glass on content"]', '--style-overrides', '{"surface":"dark","density":"compact"}', env=dict(os.environ, HOME=directory))
            self.assertEqual(result.returncode, 0, result.stderr)
            gallery = Path(json.loads(result.stdout)['gallery'])
            accepted = self.gate(gallery)
            self.assertEqual(accepted.returncode, 0, accepted.stdout)
            assertions = r"""const n=window.navigationDemo;
const click=s=>{const e=document.querySelector(s);assert.ok(e,s);e.click();};
const current=()=>n.currentScreen();
const initial=CONFIG.initial_state;
assert.equal(document.querySelector('#sheet').hidden,initial.overlay!=='settings');
assert.equal(document.querySelector('#screen').hasAttribute('inert'),initial.overlay==='settings');
assert.equal(document.querySelector('#overflow-menu').hidden,!initial.overflow_open);
if(initial.overlay==='settings'){assert.equal(document.querySelector('#sheet').dataset.detent,initial.detent);assert.equal(document.querySelector('#sheet').dataset.screen,'settings');}
if(n.state.overlay){click('#close-sheet');}
while(n.state.tabs[n.state.activeTab].history.length){click('#back');}
if(A.kind==='stack'&&document.querySelector('#overflow-menu').hidden){click('#overflow');}
click('.tab[data-screen="capture"]');assert.equal(current(),'capture');
const details=document.querySelector('#screen .secondary-actions');assert.ok(details);assert.equal(details.open,false);
assert.equal(document.querySelector('#screen [data-frequency="P3"]'),null);details.open=true;
click('#screen .secondary-actions [data-action-index="1"]');assert.equal(n.state.commits.configured.count,1);
click('#overflow');assert.equal(document.querySelector('#overflow-menu').hidden,false);click('[data-overflow-action]');assert.equal(n.state.commits.archived.count,1);assert.equal(document.querySelector('#overflow-menu').hidden,true);
click('#screen [data-action-index="0"]');assert.equal(current(),'todo');assert.equal(n.state.tabs.capture.history.join(','),'capture');
n.performAction('todo',0);assert.equal(current(),'todo');n.popScreen();assert.equal(current(),'capture');assert.equal(n.state.commits.saved.count,1);
const todoHistory=n.state.tabs.todo.history.length;n.switchTab('todo');assert.equal(n.state.tabs.todo.history.length,todoHistory);n.switchTab('capture');n.pushScreen('todo');assert.equal(n.state.tabs.capture.history.join(','),'capture');click('#back');assert.equal(current(),'capture');
click('#open-sheet');assert.equal(n.state.overlay.screen,'settings');assert.equal(document.querySelector('#screen').getAttribute('inert'),'');assert.equal(document.querySelector('#sheet').dataset.detent,'medium');
click('#large-sheet');assert.equal(document.querySelector('#sheet').dataset.detent,'large');click('#medium-sheet');assert.equal(document.querySelector('#sheet').dataset.detent,'medium');
click('#sheet [data-transition-index="0"]');assert.equal(n.state.overlay.screen,'organize');click('#popover-content [data-action-index="0"]');assert.equal(n.state.commits.organized.count,1);assert.equal(n.state.overlay,null);
click('#open-sheet');click('#sheet [data-action-index="0"]');assert.equal(n.state.commits.configured.count,2);assert.equal(n.state.overlay,null);assert.equal(document.querySelector('#screen').getAttribute('inert'),null);
"""


            self.node_batch([(gallery / f'app{i:02d}.html', assertions) for i in range(1, 5)])
            original = (gallery / 'app02.html').read_text()
            (gallery / 'app02.html').write_text((gallery / 'app01.html').read_text())
            self.assertNotEqual(self.gate(gallery).returncode, 0)
            (gallery / 'app02.html').write_text(original)
            page = gallery / 'app01.html'
            text = page.read_text()
            runtime = DESIGN_CATALOG.NAVIGATION.ASSETS / 'navigation-demo.js'
            page.write_text(text.replace(runtime.read_text(), '/* .onclick= addEventListener */'))
            self.assertNotEqual(self.gate(gallery).returncode, 0)

    def test_known_and_open_gallery_rounds_gate_runtime_and_correspondence(self):
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            for known in (False, True):
                options = ['--direction', 'VS-007', '--screen-content', 'Transcript timeline'] if known else []
                result = run('scaffold-gallery', '--goal', 'known' if known else 'open', '--round', '1', '--platform', 'mobile', '--count', '10', *options, env=dict(os.environ, HOME=directory))
                self.assertEqual(result.returncode, 0, result.stderr)
                gallery = Path(json.loads(result.stdout)['gallery'])
                accepted = self.gate(gallery)
                self.assertEqual(accepted.returncode, 0, accepted.stdout)
                evidence = json.loads(accepted.stdout)['evidence'][0]
                self.assertEqual(evidence['checked_pairs'], 45)
                self.assertGreaterEqual(evidence['minimum_distance'], 2)
                manifest = json.loads((gallery / 'manifest.json').read_text())
                if known: self.assertEqual({v['archetype'] for v in manifest['variants']}, {'VS-007'})
                topology_signatures = []
                for v in manifest['variants']:
                    text = (gallery / f"{v['id']}.html").read_text()
                    topology_signatures.append(EVIDENCE.topology_signature(text)[1])
                self.assertEqual(len(set(topology_signatures)), 10)
                extra = 'assert.match(document.querySelector(".hero p").textContent,/Transcript timeline/);' if known else ''
                variant_assertion = extra + r'''const tabs=[...document.querySelectorAll('[role=tab]')];
if(tabs.length){tabs[1].click();assert.equal(tabs[1].getAttribute('aria-selected'),'true');assert.equal(document.getElementById('panel-detail').hidden,false);}
const next=document.getElementById('next-pocket');if(next){const before=document.querySelector('.stack button').dataset.depth;next.click();assert.notEqual(document.querySelector('.stack button').dataset.depth,before);}
document.getElementById('continue').click();assert.equal(document.getElementById('action-state').textContent,'Direction selected');
document.getElementById('reset-view').click();assert.equal(document.getElementById('action-state').textContent,'View reset');'''
                self.node_batch([(gallery / (v['id'] + '.html'), variant_assertion) for v in manifest['variants']])
                for i in range(2, 11): (gallery / f'v{i:02d}.html').write_text((gallery / 'v01.html').read_text())
                self.assertNotEqual(self.gate(gallery).returncode, 0)

    def test_object_commit_only_and_legacy_edge_fallback_execute_as_authored(self):
        schemes = DESIGN_CATALOG.NAVIGATION.starter_schemes('Voice notes')
        for scheme in schemes:
            scheme['screens'][0]['transitions'] = [{'type': 'pushScreen', 'to': 'todo'}]
        schemes[0]['screens'][0]['actions'] = [{'label': 'Record note', 'frequency': 'P0', 'commit': 'captured-only'}]
        for scheme in schemes[1:]:
            scheme['screens'][0]['actions'] = ['Legacy capture']
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            result = run('scaffold-gallery', '--goal', 'optional-action', '--round', '1', '--platform', 'mobile', '--mode', 'app-nav',
                         '--app-flows-json', json.dumps({'schemes': schemes}), env=dict(os.environ, HOME=directory))
            self.assertEqual(result.returncode, 0, result.stderr)
            gallery = Path(json.loads(result.stdout)['gallery'])
            self.assertEqual(self.gate(gallery).returncode, 0)
            self.node(gallery / 'app01.html', r'''const n=window.navigationDemo;
assert.equal(n.currentScreen(),'todo');document.getElementById('back').click();assert.equal(n.currentScreen(),'capture');
const tabsBefore=JSON.stringify(n.state.tabs);assert.equal(n.state.commits['captured-only'],undefined);document.querySelector('#screen [data-action-index="0"]').click();assert.equal(JSON.stringify(n.state.tabs),tabsBefore);
assert.equal(n.currentScreen(),'capture');assert.equal(n.state.tabs.capture.history.length,0);assert.equal(n.state.commits['captured-only'].count,1);
assert.equal(n.state.activeTab,'capture');assert.equal(n.state.overlay,null);
document.querySelector('#screen [data-action-index="0"]').click();assert.equal(n.state.commits['captured-only'].count,2);assert.equal(n.currentScreen(),'capture');assert.equal(n.state.tabs.capture.history.length,0);''')
            legacy_assertion = r'''const n=window.navigationDemo;
if(n.state.overlay)document.getElementById('close-sheet').click();
document.querySelector('.tab[data-screen="capture"]').click();assert.equal(n.currentScreen(),'capture');
const action=document.querySelector('#screen [data-action-index="0"]');assert.equal(action.textContent,'Legacy capture');action.click();
assert.equal(n.currentScreen(),'todo');assert.equal(n.state.activeTab,'capture');assert.equal(n.state.tabs.capture.history.join(','),'capture');
document.getElementById('back').click();assert.equal(n.currentScreen(),'capture');assert.equal(n.state.tabs.capture.history.length,0);'''
            self.node_batch([(gallery / f'app{i:02d}.html', legacy_assertion) for i in (2, 3, 4)])

    def test_both_gallery_indexes_require_canonical_round_bindings(self):
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            blog = Path(directory) / 'blog'
            blog.mkdir()
            for mode in ('screen', 'app-nav'):
                result = run('scaffold-gallery', '--goal', mode, '--round', '2', '--platform', 'mobile', '--mode', mode,
                             '--blog-repo', str(blog), env=dict(os.environ, HOME=directory))
                self.assertEqual(result.returncode, 0, result.stderr)
                gallery = Path(json.loads(result.stdout)['gallery'])
                blog_gallery = blog / 'demos' / mode / 'r2'
                index = gallery / 'index.html'
                canonical = index.read_text()
                self.assertEqual(self.gate(gallery).returncode, 0)
                self.assertEqual(self.gate(blog_gallery).returncode, 0)
                replacements = ['<!doctype html><p>No variants or selection controls available.</p>',
                                canonical.replace('screen', 'forged-screen') if mode == 'screen' else canonical.replace('app01.html', 'app99.html')]
                if mode == 'screen':
                    replacements.extend([canonical[:canonical.index('<script id="gallery-config"')] + '</body></html>',
                                         canonical.replace('"round": 2', '"round": 99')])
                for html in replacements:
                    with self.subTest(mode=mode, html=html[:80]):
                        index.write_text(html)
                        rejected = self.gate(gallery)
                        self.assertNotEqual(rejected.returncode, 0, rejected.stdout)
                        self.assertTrue(any('index.html' in error for error in json.loads(rejected.stdout)['errors']))
                index.write_text(canonical)
                self.assertEqual(self.gate(gallery).returncode, 0)

    def test_invalid_graph_rejects_before_artifact_creation(self):
        schemes = DESIGN_CATALOG.NAVIGATION.starter_schemes()
        schemes[0]['screens'][0]['transitions'] = [{'type': 'bogus', 'to': 'missing'}]
        with self.assertRaisesRegex(ValueError, 'invalid transition'):
            DESIGN_CATALOG._load_app_flows(types.SimpleNamespace(app_flows_json=json.dumps({'schemes': schemes})))


class IngestTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT)
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.catalog = self.directory / "catalog.json"
        self.markdown = self.directory / "matrix.md"
        self.catalog.write_bytes(CATALOG.read_bytes())
        self.markdown.write_bytes(MARKDOWN.read_bytes())

    def ingest(self, *args):
        return run("ingest", *args, "--catalog", str(self.catalog),
                   "--markdown", str(self.markdown))

    def snapshot(self):
        return self.catalog.read_bytes(), self.markdown.read_bytes()

    def test_classification_and_dry_run(self):
        before = self.snapshot()
        for text, category, prefix in (
            ("Link chart segments with a summary", "data-linkage", "IP"),
            ("图表联动统计", "data-linkage", "IP"),
            ("Search and sort with scoped recovery", "filter-sort-recovery", "IP"),
            ("搜索无结果时保留排序", "filter-sort-recovery", "IP"),
            ("Select a record for the detail pane", "master-detail-flow", "IP"),
            ("主从详情保持位置", "master-detail-flow", "IP"),
            ("Responsive grid spacing and alignment", "layout-craft", "IP"),
            ("容器布局间距对齐", "layout-craft", "IP"),
            ("Swipe a spring-loaded card", "gesture-physical", "MP"),
            ("揭角手势带弹簧回位", "gesture-physical", "MP"),
            ("Confirm destructive changes with undo", "confirmation-safety", "MP"),
            ("删除前确认并可撤销", "confirmation-safety", "MP"),
            ("Scrub the navigation toolbar", "spatial-navigation", "MP"),
            ("工具栏滑选导航", "spatial-navigation", "MP"),
            ("Like reaction badge feedback", "micro-feedback-social", "MP"),
            ("点赞表情反馈", "micro-feedback-social", "MP"),
            ("Drag and drop files on a drop target", "drag-drop-choreography", "MP"),
            ("拖入文件夹时显示拖放落点", "drag-drop-choreography", "MP"),
            ("An unrecognized visual idea", "layout-craft", "IP"),
        ):
            with self.subTest(text=text):
                result = self.ingest("--text", text, "--dry-run", "--force")
                self.assertEqual(result.returncode, 0, result.stderr)
                data = json.loads(result.stdout)
                self.assertEqual(data["classification"]["category"], category)
                self.assertEqual(data["classification"]["prefix"], prefix)
                self.assertEqual(data["pattern"]["id"], "IP-009" if prefix == "IP" else "MP-011")
                self.assertEqual(data["pattern"]["motion_tier"], "M1" if prefix == "IP" else "M2")
                self.assertTrue(data["dry_run"])
                self.assertFalse(data["created"])
                self.assertEqual(data["actions"], [])
        self.assertEqual(self.snapshot(), before)

    def test_numbering_uses_maximum_per_prefix_and_persists_render(self):
        catalog = json.loads(self.catalog.read_text(encoding="utf-8"))
        extra = dict(catalog["patterns"][-1], id="IP-042")
        catalog["patterns"].insert(0, extra)
        self.catalog.write_text(json.dumps(catalog), encoding="utf-8")
        for text, expected in (("Responsive editorial grid", "IP-043"),
                               ("Swipe an elastic paper edge", "MP-011"),
                               ("Align a compact calendar layout", "IP-044")):
            with self.subTest(expected=expected):
                result = self.ingest("--text", text)
                self.assertEqual(result.returncode, 0, result.stderr)
                data = json.loads(result.stdout)
                self.assertTrue(data["created"])
                self.assertFalse(data["dry_run"])
                self.assertEqual(data["duplicate_decision"], "unique")
                self.assertEqual(data["actions"], ["write_catalog", "render_markdown"])
                stored = json.loads(self.catalog.read_text(encoding="utf-8"))["patterns"][-1]
                self.assertEqual(stored, data["pattern"])
                self.assertEqual(stored["id"], expected)
                for field in ("source_prompt_zh", "canonical_prompt", "state_machine",
                              "web_implementation", "mobile_implementation", "token_guardrails"):
                    self.assertTrue(stored[field], field)
                self.assertIn(expected, self.markdown.read_text(encoding="utf-8"))
                check = run("render", "--check", "--catalog", str(self.catalog),
                            "--markdown", str(self.markdown))
                self.assertEqual(check.returncode, 0, check.stderr)

    def test_duplicate_lists_all_matches_and_force(self):
        catalog = json.loads(self.catalog.read_text(encoding="utf-8"))
        existing = next(item for item in catalog["patterns"] if item["id"] == "IP-001")
        catalog["patterns"].append(dict(existing, id="IP-099"))
        self.catalog.write_text(json.dumps(catalog), encoding="utf-8")
        before = self.snapshot()
        for flags in ([], ["--dry-run"]):
            blocked = self.ingest("--text", existing["source_prompt_zh"], *flags)
            self.assertEqual(blocked.returncode, 2, blocked.stderr)
            data = json.loads(blocked.stdout)
            self.assertEqual(data["duplicate_decision"], "blocked")
            self.assertEqual({item["id"] for item in data["duplicate_matches"]}, {"IP-001", "IP-099"})
            self.assertFalse(data["created"])
            self.assertEqual(self.snapshot(), before)
        ptodo = self.ingest("--text", existing["source_prompt_zh"], "--force", "--dry-run")
        self.assertEqual(ptodo.returncode, 0, ptodo.stderr)
        self.assertEqual(json.loads(ptodo.stdout)["duplicate_decision"], "forced")
        self.assertEqual(self.snapshot(), before)
        forced = self.ingest("--text", existing["source_prompt_zh"], "--force")
        self.assertEqual(forced.returncode, 0, forced.stderr)
        data = json.loads(forced.stdout)
        self.assertEqual(data["duplicate_decision"], "forced")
        self.assertEqual(data["pattern"]["id"], "IP-100")
        self.assertTrue(data["created"])

    def test_duplicate_similarity_threshold(self):
        catalog = json.loads(self.catalog.read_text(encoding="utf-8"))
        base = catalog["patterns"][0]
        catalog["patterns"] = [dict(base, name="different name", aliases=[],
                                    source_prompt_zh="alpha beta gamma delta epsilon zeta",
                                    canonical_prompt="different canonical prompt")]
        self.catalog.write_text(json.dumps(catalog), encoding="utf-8")
        before = self.snapshot()
        for text, expected in (("alpha beta gamma delta epsilon theta", 2),
                               ("alpha eta beta theta gamma delta", 0)):
            result = self.ingest("--text", text, "--dry-run")
            self.assertEqual(result.returncode, expected, result.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_mixed_and_all_duplicate_batch_codes(self):
        existing = json.loads(self.catalog.read_text(encoding="utf-8"))["patterns"][0]
        mixed = self.ingest("--text", f"- {existing['source_prompt_zh']}\n- brand-new mixed batch", "--no-jev")
        self.assertEqual(mixed.returncode, 0, mixed.stderr)
        mixed_data = json.loads(mixed.stdout)
        self.assertEqual(len(mixed_data["created_items"]), 1)
        self.assertEqual(len(mixed_data["duplicate_items"]), 1)
        self.assertEqual(mixed_data["duplicate_items"][0]["id"], existing["id"])
        all_duplicate = self.ingest("--text", f"- {existing['source_prompt_zh']}\n- {existing['source_prompt_zh']}", "--no-jev")
        self.assertEqual(all_duplicate.returncode, 2, all_duplicate.stderr)
        self.assertEqual(len(json.loads(all_duplicate.stdout)["created_items"]), 0)

    def test_image_cli_routing_and_input_validation(self):
        args = DESIGN_CATALOG.parser().parse_args([
            "ingest", "--image", "mock.png", "--no-jev", "--catalog", str(self.catalog),
            "--markdown", str(self.markdown), "--dry-run"])
        original = DESIGN_CATALOG.ocr_image
        try:
            DESIGN_CATALOG.ocr_image = lambda path: "OCR routed prompt"
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(DESIGN_CATALOG.command(args), 0)
            self.assertIn("OCR routed prompt", output.getvalue())
        finally:
            DESIGN_CATALOG.ocr_image = original
        self.assertEqual(self.ingest("--text", "text", "--image", "image.png").returncode, 2)
        self.assertEqual(run("ingest").returncode, 2)

    def test_split_and_no_split_batch_compact(self):
        prompt = "Context before\n• first linked chart\n2、second filter\n③ third detail\n(4) fourth layout\n**Fifth**: fifth gesture\nContext after"
        result = self.ingest("--text", prompt, "--no-jev", "--compact")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 5)
        self.assertEqual(len(json.loads(self.catalog.read_text(encoding="utf-8"))["patterns"]), 23)
        single = self.ingest("--text", "- first\n- second", "--no-split", "--no-jev", "--dry-run")
        self.assertEqual(single.returncode, 0, single.stderr)
        self.assertEqual(json.loads(single.stdout)["pattern"]["source_prompt_zh"], "- first\n- second")

    def test_mocked_jev_filter_category_and_motion(self):
        args = types.SimpleNamespace(no_jev=False, jev_url="http://unused", category=None, motion_tier=None)
        original = DESIGN_CATALOG.jev_result
        try:
            DESIGN_CATALOG.jev_result = lambda text, args: {
                "noul": 0.9, "is_design_pattern": True, "category": "data-linkage",
                "category_confidence": 0.9, "motion_tier": "M3", "motion_confidence": 0.9,
            }
            result = DESIGN_CATALOG.classify_segment("chart linkage", args)
            self.assertEqual(result[:2], ("data-linkage", "M3"))
            DESIGN_CATALOG.jev_result = lambda text, args: {"noul": 0.1, "is_design_pattern": True}
            self.assertIsNone(DESIGN_CATALOG.classify_segment("prose", args))
        finally:
            DESIGN_CATALOG.jev_result = original

    def test_image_ocr_injection_and_empty_error(self):
        completed = type("Completed", (), {"stdout": "中文 heading\nEnglish prompt\n"})()
        self.assertEqual(DESIGN_CATALOG.ocr_image("image.png", lambda *a, **k: completed),
                         "中文 heading\nEnglish prompt")
        empty = type("Completed", (), {"stdout": "  "})()
        with self.assertRaises(ValueError):
            DESIGN_CATALOG.ocr_image("image.png", lambda *a, **k: empty)

    def test_file_input_and_overrides(self):
        prompt = self.directory / "prompt.txt"
        text = "  面板布局\n  保留完整的需求与层级。  \n"
        prompt.write_text(text, encoding="utf-8")
        result = self.ingest("--file", str(prompt), "--id", "IP-123", "--category", "layout-craft",
                             "--platforms", " web, mobile ", "--surface-modes", "Read,Experience",
                             "--motion-tier", "M3")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["classification"]["source"], "override")
        item = data["pattern"]
        self.assertEqual(item["id"], "IP-123")
        self.assertEqual(item["source_prompt_zh"], text.strip())
        self.assertEqual(item["canonical_prompt"], "面板布局 保留完整的需求与层级。")
        self.assertEqual(item["platforms"], ["web", "mobile"])
        self.assertEqual(item["surface_modes"], ["Read", "Experience"])
        self.assertEqual(item["motion_tier"], "M3")
        self.assertEqual(data["paths"], {"catalog": str(self.catalog), "markdown": str(self.markdown)})
        self.assertTrue(data["created"])

    def test_invalid_input_and_overrides_never_write(self):
        before = self.snapshot()
        for args in (
            [], ["--text", "one", "--file", "other"],
            ["--text", "grid", "--category", "code-to-video"],
            ["--text", "grid", "--platforms", "tablet"],
            ["--text", "grid", "--platforms", ""],
            ["--text", "grid", "--surface-modes", "Unknown"],
            ["--text", "grid", "--motion-tier", "M5"],
            ["--text", "grid", "--id", "T-001"],
            ["--text", "grid", "--id", "IP-not-numeric"],
        ):
            with self.subTest(args=args):
                result = self.ingest(*args)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("error:", result.stderr)
        for args in (
            ["--text", " \n "],
            ["--file", str(self.directory / "missing.txt")],
            ["--text", "grid", "--id", "MP-123"],
            ["--text", "grid", "--id", "IP-001", "--force"],
        ):
            with self.subTest(args=args):
                result = self.ingest(*args)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("error:", result.stderr)
        empty = self.directory / "empty.txt"
        empty.write_text("", encoding="utf-8")
        self.assertEqual(self.ingest("--file", str(empty)).returncode, 1)
        self.assertEqual(self.snapshot(), before)


class TaxonomyV2AndVaultTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT)
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.taxonomy = self.directory / "taxonomy-v2.json"
        self.vault_dir = self.directory / "vault"
        self.vault_dir.mkdir(parents=True)
        src_refs = SCRIPT.parents[1] / "scripts" / "data"
        self.taxonomy.write_bytes((src_refs / "taxonomy-v2.json").read_bytes())
        for vf in ("desktop-macos.json", "mobile-ios.json", "web.json"):
            (self.vault_dir / vf).write_bytes((src_refs / "vault" / vf).read_bytes())

    def test_jev_fast_path_and_llm_fallback_and_learn(self):
        # 1. Fast path (single dimension, high confidence desktop + chart-dataviz)
        fast = run(
            "classify",
            "--text", "macOS 菜单栏 NSPopover 里的折线图 Swift Charts，hover 时高亮数据",
            "--no-jev",
            "--taxonomy", str(self.taxonomy),
            "--vault-dir", str(self.vault_dir),
        )
        self.assertEqual(fast.returncode, 0, fast.stderr)
        fast_data = json.loads(fast.stdout)["results"][0]
        self.assertEqual(fast_data["route_stage"], "stage1_jev_fast_path")
        self.assertEqual(fast_data["platforms"], ["desktop"])
        self.assertEqual(fast_data["primary_dimension"], "chart-dataviz")

        # 2. Compound multi-dimension prompt triggers Stage 2 LLM fallback & decomposes into atomic cards
        compound = run(
            "classify",
            "--text", "iOS TabView 液态玻璃 Liquid Glass 导航栏配深色模式 P3 主题配色方案与折线图统计",
            "--no-jev",
            "--learn",
            "--taxonomy", str(self.taxonomy),
            "--vault-dir", str(self.vault_dir),
        )
        self.assertEqual(compound.returncode, 0, compound.stderr)
        comp_payload = json.loads(compound.stdout)
        comp_res = comp_payload["results"][0]
        self.assertEqual(comp_res["route_stage"], "stage2_llm_fallback")
        self.assertTrue(comp_res["needs_llm_fallback"])
        self.assertGreaterEqual(len(comp_res["cards"]), 2)
        self.assertTrue(comp_payload["learned_keywords_updated"])

        # 3. Noise rejection via Jev noul < 0.40
        noise = run(
            "classify",
            "--text", "unrelated backend sql migration log",
            "--mock-jev-json", json.dumps({"is_design_inspiration": {"noul": 0.12}}),
            "--taxonomy", str(self.taxonomy),
            "--vault-dir", str(self.vault_dir),
        )
        self.assertEqual(noise.returncode, 0, noise.stderr)
        self.assertEqual(json.loads(noise.stdout)["results"][0]["status"], "noise_skipped")

    def test_vault_ingest_and_progressive_disclosure_search(self):
        ing = run(
            "vault-ingest",
            "--text", "macOS NavigationSplitView 侧边栏使用 Liquid Glass 悬浮材质并支持快捷键收起",
            "--no-jev",
            "--taxonomy", str(self.taxonomy),
            "--vault-dir", str(self.vault_dir),
        )
        self.assertEqual(ing.returncode, 0, ing.stderr)
        ing_data = json.loads(ing.stdout)
        self.assertGreaterEqual(ing_data["created_count"], 1)

        search = run(
            "vault-search",
            "--platform", "desktop",
            "--dimension", "glass-material",
            "--query", "Liquid Glass 侧边栏",
            "--taxonomy", str(self.taxonomy),
            "--vault-dir", str(self.vault_dir),
        )
        self.assertEqual(search.returncode, 0, search.stderr)
        s_data = json.loads(search.stdout)
        self.assertIn("liquid-glass.md", s_data["progressive_disclosure"]["hig_files_to_load"])
        self.assertGreaterEqual(len(s_data["matches"]), 1)

    def test_cross_domain_archetype_remixes_and_screenshot_palette_ingest(self):
        import struct
        import zlib

        for vf in ("mobile-ios.json", "desktop-macos.json"):
            vault_doc = json.loads((self.vault_dir / vf).read_text(encoding="utf-8"))
            ids = {item["id"] for item in vault_doc["inspirations"]}
            for expected_id in ("VS-005", "VS-006", "VS-007", "VS-008", "CL-005", "CL-006", "CL-007", "CL-008", "GM-003", "LN-002", "MI-008"):
                self.assertIn(expected_id, ids, f"Missing {expected_id} in {vf}")

        # Build a deterministic 4x4 PNG in #4F97FF (Things 3 Sky Blue)
        raw = b"".join(b"\0" + bytes((0x4F, 0x97, 0xFF)) * 4 for _ in range(4))
        def chunk(kind: bytes, data: bytes) -> bytes:
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        shot = self.directory / "shot.png"
        shot.write_bytes(
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw))
            + chunk(b"IEND", b"")
        )
        palette = DESIGN_CATALOG._parse_png_palette(shot, top=3)
        self.assertEqual(len(palette), 1)
        self.assertEqual(palette[0]["hex"], "#4C94FC")

        ing = run(
            "vault-ingest",
            "--text", "Things 3 纸感留白圆圈打勾跨界到平铺训练计划表",
            "--measure-palette", str(shot),
            "--archetype-ref", "VS-005",
            "--no-jev",
            "--taxonomy", str(self.taxonomy),
            "--vault-dir", str(self.vault_dir),
        )
        self.assertEqual(ing.returncode, 0, ing.stderr)
        payload = json.loads(ing.stdout)
        self.assertEqual(payload["archetype_ref"], "VS-005")
        self.assertTrue(payload["measured_palette"])
        self.assertEqual(payload["created_cards"][0]["archetype_ref"], "VS-005")
        self.assertTrue(payload["created_cards"][0]["measured_palette"])

    def test_vault_ingest_multimodal_metadata_and_url_only(self):
        image = self.directory / "shot.png"
        image.write_bytes(b"not-an-image")
        result = run("vault-ingest", "--text", "Liquid Glass mobile card", "--image", str(image),
                     "--measure-palette", str(image), "--url", "https://example.com/a,https://example.com/a",
                     "--source-url", "https://example.com/b", "--html-recipe-ref", "recipe-v1",
                     "--archetype-ref", "VS-005", "--no-jev", "--taxonomy", str(self.taxonomy),
                     "--vault-dir", str(self.vault_dir))
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        card = payload["created_cards"][0]
        self.assertEqual(card["source_urls"], ["https://example.com/a", "https://example.com/b"])
        self.assertEqual(card["html_recipe_ref"], "recipe-v1")
        self.assertEqual(card["image_assets"], [str(image)])
        url_only = run("vault-ingest", "--url", "https://example.com/only", "--no-jev",
                       "--taxonomy", str(self.taxonomy), "--vault-dir", str(self.vault_dir), "--dry-run")
        self.assertEqual(url_only.returncode, 0, url_only.stderr)
        self.assertEqual(json.loads(url_only.stdout)["created_count"], 1)

    def test_curated_text_skips_ocr_and_missing_image_writes_nothing(self):
        image = self.directory / "existing.png"
        image.write_bytes(b"valid-path-placeholder")
        args = DESIGN_CATALOG.parser().parse_args(["vault-ingest", "--text", "curated visual note", "--image", str(image), "--no-jev", "--taxonomy", str(self.taxonomy), "--vault-dir", str(self.vault_dir)])
        with mock.patch.object(DESIGN_CATALOG, "ocr_image", side_effect=AssertionError("OCR must not run")):
            self.assertEqual(DESIGN_CATALOG.command(args), 0)
        stored = json.loads((self.vault_dir / "mobile-ios.json").read_text())
        self.assertTrue(any(card.get("image_assets") == [str(image)] for card in stored["inspirations"]))
        before = {path.name: path.read_bytes() for path in self.vault_dir.glob("*.json")}
        missing = run("vault-ingest", "--text", "note", "--image", str(self.directory / "missing.png"), "--no-jev", "--taxonomy", str(self.taxonomy), "--vault-dir", str(self.vault_dir))
        self.assertEqual(before, {path.name: path.read_bytes() for path in self.vault_dir.glob("*.json")})
        self.assertNotEqual(missing.returncode, 0)

    def test_scaffold_gallery_writes_safe_interactive_bundle(self):
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            env = os.environ.copy()
            env["HOME"] = directory
            result = run("scaffold-gallery", "--goal", "goal-a", "--round", "1", "--platform", "mobile", "--count", "10",
                         "--session-anti-patterns", "[\"no top capsule\"]", "--style-overrides", "{\"density\":\"airy\"}", env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            gallery = Path(directory) / "Development/handoff/goal-a/r1"
            self.assertTrue((gallery / "index.html").is_file())
            self.assertTrue((gallery / "screen.css").is_file())
            self.assertIn("feDisplacementMap", (gallery / "screen.css").read_text())
            self.assertIn("feDisplacementMap", (gallery / "v01.html").read_text())
            manifest = json.loads((gallery / "manifest.json").read_text())
            self.assertEqual(len(manifest["variants"]), 10)
            self.assertEqual(manifest["session_anti_patterns"], ["no top capsule"])
            self.assertEqual(manifest["style_overrides"], {"density": "airy"})
            duplicate = run("scaffold-gallery", "--goal", "goal-a", "--round", "1", "--platform", "mobile", env=env)
            self.assertNotEqual(duplicate.returncode, 0)

    def test_gallery_mounts_screen_and_app_nav_to_explicit_blog_repo(self):
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            home = Path(directory)
            blog = home / "blog"
            blog.mkdir()
            env = dict(os.environ, HOME=str(home))
            screen = run("scaffold-gallery", "--goal", "mount-screen", "--round", "1", "--platform", "mobile",
                         "--blog-repo", str(blog), env=env)
            self.assertEqual(screen.returncode, 0, screen.stderr)
            payload = json.loads(screen.stdout)
            self.assertEqual(payload["blog_demo_url"], "https://leepepe.github.io/demos/mount-screen/r1/")
            self.assertTrue((blog / "demos/mount-screen/r1/index.html").is_file())
            self.assertEqual((blog / "demos/mount-screen/r1/v01.html").read_bytes(),
                             (home / "Development/handoff/mount-screen/r1/v01.html").read_bytes())
            app = run("scaffold-gallery", "--goal", "mount-app", "--round", "2", "--platform", "mobile",
                      "--mode", "app-nav", "--blog-repo", str(blog), env=env)
            self.assertEqual(app.returncode, 0, app.stderr)
            self.assertTrue((blog / "demos/mount-app/r2/index.html").is_file())
            self.assertIn("blog_demo_url", json.loads(app.stdout))

    def test_cleanup_demo_preserves_handoff_receipts_and_rejects_unsafe_paths(self):
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            root = Path(directory)
            handoff = root / "handoff" / "goal-clean"
            (handoff / "r1").mkdir(parents=True)
            (handoff / "app-nav-r2").mkdir()
            (handoff / "demos/nested").mkdir(parents=True)
            (handoff / "receipts").mkdir()
            for name in ("spec.md", "ledger.md"):
                (handoff / name).write_text(name)
            blog = root / "blog"
            (blog / "demos/goal-clean/r1").mkdir(parents=True)
            result = run("cleanup-demo", "--goal", "goal-clean", "--handoff-root", str(root / "handoff"),
                         "--blog-repo", str(blog))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((blog / "demos/goal-clean").exists())
            self.assertFalse((handoff / "r1").exists())
            self.assertFalse((handoff / "app-nav-r2").exists())
            self.assertFalse((handoff / "demos").exists())
            self.assertTrue((handoff / "spec.md").is_file())
            self.assertTrue((handoff / "ledger.md").is_file())
            self.assertTrue((handoff / "receipts").is_dir())
            unsafe = run("cleanup-demo", "--goal", "../escape", "--handoff-root", str(root / "handoff"),
                         "--blog-repo", str(blog))
            self.assertNotEqual(unsafe.returncode, 0)

    def test_cleanup_demo_rejects_nested_symlink_without_mutation(self):
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            root = Path(directory)
            handoff = root / "handoff" / "goal-links"
            (handoff / "r1/assets").mkdir(parents=True)
            outside = root / "outside"
            outside.mkdir()
            (handoff / "r1/assets/escape").symlink_to(outside, target_is_directory=True)
            (handoff / "spec.md").write_text("keep")
            blog = root / "blog"
            (blog / "demos/goal-links/r1").mkdir(parents=True)
            result = run("cleanup-demo", "--goal", "goal-links", "--handoff-root", str(root / "handoff"),
                         "--blog-repo", str(blog))
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue((handoff / "r1/assets/escape").is_symlink())
            self.assertTrue((blog / "demos/goal-links/r1").is_dir())

    def test_web_optical_recipe_ingest_cannot_contaminate_native_vaults(self):
        recipe = "~/Development/handoff/apple-liquid-glass-html-recipe/"
        taxonomy_before = self.taxonomy.read_bytes()
        inputs = [("iOS SwiftUI liquid glass control", ["--html-recipe-ref", recipe]),
                  ("iOS SwiftUI liquid glass control", ["--source-url", "https://example.org/apple-liquid-glass-html-recipe/"]),
                  ("iOS SwiftUI feDisplacementMap liquid glass control", [])]
        for text, extra in inputs:
            with self.subTest(extra=extra, text=text):
                result = run("vault-ingest", "--text", text, *extra, "--no-jev",
                             "--taxonomy", str(self.taxonomy), "--vault-dir", str(self.vault_dir))
                self.assertEqual(result.returncode, 0, result.stderr)
                cards = json.loads(result.stdout)["created_cards"]
                self.assertTrue(cards)
                for card in cards:
                    self.assertEqual(card["platforms"], ["web"])
                    self.assertIn("web_implementation", card)
                    self.assertNotIn("apple_native_primitives", card)
                for name in ("mobile-ios.json", "desktop-macos.json"):
                    native = (self.vault_dir / name).read_text()
                    self.assertNotIn("apple-liquid-glass-html-recipe", native)
                    self.assertNotIn("feDisplacementMap", native)
                self.assertEqual(self.taxonomy.read_bytes(), taxonomy_before)

    def test_gallery_optical_map_has_inward_normals_and_clear_center(self):
        svg = ET.fromstring(DESIGN_CATALOG._gallery_svg(192, 96))
        ns = {"s": "http://www.w3.org/2000/svg"}
        image = svg.find(".//s:feImage", ns)
        png = base64.b64decode(image.attrib["href"].split(",", 1)[1])
        width, height = struct.unpack("!II", png[16:24])
        compressed = bytearray()
        offset = 8
        while offset < len(png):
            size = struct.unpack("!I", png[offset:offset + 4])[0]
            if png[offset + 4:offset + 8] == b"IDAT":
                compressed.extend(png[offset + 8:offset + 8 + size])
            offset += size + 12
        raw = zlib.decompress(compressed)
        stride = width * 4 + 1

        def pixel(x, y):
            self.assertEqual(raw[y * stride], 0)
            start = y * stride + 1 + x * 4
            return tuple(raw[start:start + 4])

        self.assertEqual(pixel(width // 2, height // 2), (128, 128, 128, 255))
        left, right = pixel(2, height // 2), pixel(width - 3, height // 2)
        top, bottom = pixel(width // 2, 2), pixel(width // 2, height - 3)
        self.assertGreater(left[0], 128)
        self.assertLess(right[0], 128)
        self.assertEqual((left[1], right[1]), (128, 128))
        self.assertGreater(top[1], 128)
        self.assertLess(bottom[1], 128)
        self.assertEqual((top[0], bottom[0]), (128, 128))
        self.assertTrue(all(value > 128 for value in pixel(10, 10)[:2]))
        self.assertGreater(len({pixel(x, height // 2)[0] for x in range(1, 12)}), 5)
        light = [pixel(x, y)[2] for y in range(height) for x in range(width)]
        self.assertLess(min(light), 128)
        self.assertGreater(max(light), 128)
        scales = [float(node.attrib["scale"]) for node in svg.findall(".//s:feDisplacementMap", ns)]
        self.assertEqual(len(scales), 3)
        self.assertAlmostEqual(scales[0] + scales[2], 2 * scales[1])

    def test_gallery_rejects_unsafe_session_data_and_parent_symlink_before_writing(self):
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            env = dict(os.environ, HOME=directory)
            base = ["scaffold-gallery", "--goal", "safe-goal", "--round", "1", "--platform", "web"]
            for option, value in (("--style-overrides", "{bad"),
                                  ("--style-overrides", '{"density":{}}'),
                                  ("--session-anti-patterns", "[1]")):
                rejected = run(*base, option, value, env=env)
                self.assertNotEqual(rejected.returncode, 0)
                self.assertFalse((Path(directory) / "Development/handoff/safe-goal").exists())
            root = Path(directory) / "Development/handoff"
            root.mkdir(parents=True)
            outside = Path(directory) / "product"
            outside.mkdir()
            (root / "safe-goal").symlink_to(outside, target_is_directory=True)
            rejected = run(*base, env=env)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertEqual(list(outside.iterdir()), [])

    def test_gallery_keeps_session_text_inert_in_html_and_inline_script(self):
        payload = '</script><img src=x onerror="window.injected=true">'
        manifest = {"goal": "safe-goal", "round": 1, "platform": "mobile",
                    "frame": {"width": 390, "height": 844}, "variants": [],
                    "session_anti_patterns": [payload], "style_overrides": {"note": payload}}
        index = DESIGN_CATALOG._gallery_index(manifest)
        self.assertNotIn(payload, index)
        self.assertEqual(index.count("</script>"), 2)
        screen = DESIGN_CATALOG._gallery_html("title", "v01", "mobile",
                    {"p0": "next-action", "axis_y": "accordion", "archetype": "VS-005"},
                    [payload], {})
        self.assertNotIn(payload, screen)
        self.assertIn("&lt;/script&gt;", screen)


class PromptAndRenderedGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.evidence = EVIDENCE

    def scaffold(self, directory, mode, *options):
        count = ['--count', '10'] if mode == 'screen' else []
        return run('scaffold-gallery', '--goal', 'prompt-contract', '--round', '1', '--platform', 'web',
                   '--mode', mode, *count, *options, env=dict(os.environ, HOME=str(directory)))

    def test_default_four_screen_count_and_explicit_ten_compatibility(self):
        for extra, expected in (([], 4), (['--count', '10'], 10)):
            with self.subTest(expected=expected), tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
                result = run('scaffold-gallery', '--goal', f'count-{expected}', '--round', '1', '--platform', 'mobile', '--no-blog-mount', *extra, env=dict(os.environ, HOME=directory))
                self.assertEqual(result.returncode, 0, result.stderr)
                output = json.loads(result.stdout); gallery = Path(output['gallery']); manifest = output['manifest']
                self.assertEqual(manifest['count'], expected)
                self.assertEqual([v['id'] for v in manifest['variants']], [f'v{i:02d}' for i in range(1, expected + 1)])
                self.assertEqual(self.evidence.gallery_errors(gallery, manifest)[0], [])
                index = (gallery / 'index.html').read_text()
                for asset in ('/assets/colors.css', '/assets/strata-theme.css', '/assets/blog.css'):
                    self.assertLess(index.index(asset), index.index('<style>'))
                self.assertIn('data-lp-theme="light"', index)
                self.assertIn('class="site-header shell"', index)
                self.assertIn('class="gallery-breadcrumbs site-nav"', index)
                gate = _inprocess_gallery_gate(gallery, platform='mobile')
                self.assertEqual(gate.returncode, 0, gate.stdout)

    def test_starter_and_supplied_prompts_bind_verbatim_and_mount(self):
        import hashlib
        for mode, prefix, count in (('screen', 'v', 10), ('app-nav', 'app', 4)):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
                root = Path(directory)
                blog = root / 'blog'
                result = self.scaffold(root, mode, '--blog-repo', str(blog))
                self.assertEqual(result.returncode, 0, result.stderr)
                output = json.loads(result.stdout)
                gallery = Path(output['gallery']); manifest = output['manifest']
                self.assertEqual(manifest['prompt_contract']['source'], 'starter')
                self.assertEqual(len(list((gallery / 'prompts').glob('*-prompt.md'))), count)
                texts = []
                for variant in manifest['variants']:
                    relative = f'prompts/{variant["id"]}-prompt.md'
                    self.assertEqual(variant['prompt_file'], relative)
                    data = (gallery / relative).read_bytes()
                    self.assertEqual(hashlib.sha256(data).hexdigest(), variant['prompt_sha256'])
                    self.assertEqual(data, (blog / 'demos/prompt-contract/r1' / relative).read_bytes())
                    text = data.decode('utf-8'); texts.append(text)
                    for heading in ('Visual metaphor', 'Single P0', 'P1/P2 folding', 'Color and surface polarity', 'Liquid Glass optical parameters', 'Inline SVG', 'Explicit anti-patterns', 'Stage 2 handoff'):
                        self.assertIn(heading, text)
                    self.assertIn('NOT Designer-approved', text)
                self.assertEqual(len(set(texts)), count)
                metaphors = [text.split('## Visual metaphor\n', 1)[1].split('## Single P0', 1)[0].strip() for text in texts]
                self.assertEqual(len(set(metaphors)), count)
                self.assertEqual(output['files'], sum(p.is_file() for p in gallery.rglob('*')))
                errors, _ = self.evidence.gallery_errors(gallery, manifest)
                self.assertEqual(errors, [])
                # Preserve independently authored Unicode/CRLF bytes, including benign anti-pattern prose.
                supplied = root / 'designer'; supplied.mkdir()
                for i in range(1, count + 1):
                    (supplied / f'{prefix}{i:02d}-prompt.md').write_bytes(f'# Independent {i}\r\nDesigner 意图 {i}: no .ruler or .caustic-veil repeating-linear-gradient.\r\n'.encode('utf-8'))
                home = root / 'second-home'
                result = self.scaffold(home, mode, '--prompts-dir', str(supplied), '--blog-repo', str(root / 'second-blog'))
                self.assertEqual(result.returncode, 0, result.stderr)
                output = json.loads(result.stdout); gallery = Path(output['gallery']); manifest = output['manifest']
                self.assertEqual(manifest['prompt_contract']['source'], 'provided')
                for variant in manifest['variants']:
                    expected_bytes = (supplied / Path(variant['prompt_file']).name).read_bytes()
                    self.assertEqual((gallery / variant['prompt_file']).read_bytes(), expected_bytes)
                    self.assertEqual((root / 'second-blog/demos/prompt-contract/r1' / variant['prompt_file']).read_bytes(), expected_bytes)
                self.assertFalse((gallery / 'prompts/current-prompt.md').exists())
                self.assertEqual(self.evidence.gallery_errors(gallery, manifest)[0], [])
                page = gallery / manifest['variants'][0]['prompt_file']
                page.write_bytes(page.read_bytes() + b'modified')
                self.assertTrue(any('prompt binding failed' in e for e in self.evidence.gallery_errors(gallery, manifest)[0]))

    def test_invalid_prompt_sets_fail_before_gallery_or_blog_writes(self):
        for mode, prefix, count in (('screen', 'v', 10), ('app-nav', 'app', 4)):
            for invalid in ('missing', 'empty', 'non-utf8', 'file-symlink', 'directory-symlink', 'duplicate'):
                with self.subTest(mode=mode, invalid=invalid), tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
                    root = Path(directory); source = root / 'prompts'; source.mkdir()
                    for i in range(1, count + 1):
                        (source / f'{prefix}{i:02d}-prompt.md').write_text(f'Independent prompt {i}', encoding='utf-8')
                    last = source / f'{prefix}{count:02d}-prompt.md'
                    if invalid == 'missing': last.unlink()
                    elif invalid == 'empty': last.write_text('   ', encoding='utf-8')
                    elif invalid == 'non-utf8': last.write_bytes(b'\xff')
                    elif invalid == 'file-symlink':
                        last.unlink(); last.symlink_to(source / f'{prefix}01-prompt.md')
                    elif invalid == 'duplicate':
                        for path in source.iterdir():
                            path.write_text('# Candidate\nAn identical substantive section body that must not evade overlap checks.')
                    else:
                        link = root / 'linked'; link.symlink_to(source, target_is_directory=True); source = link
                    result = self.scaffold(root, mode, '--prompts-dir', str(source), '--blog-repo', str(root / 'blog'))
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse((root / 'Development/handoff/prompt-contract').exists())
                    self.assertFalse((root / 'blog').exists())

    def test_rendered_html_and_linked_imported_css_reject_stripes_debug_and_inner_controls(self):
        for mode in ('screen', 'app-nav'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
                result = self.scaffold(directory, mode, '--no-blog-mount')
                self.assertEqual(result.returncode, 0, result.stderr)
                output = json.loads(result.stdout); gallery = Path(output['gallery']); manifest = output['manifest']
                page = gallery / (manifest['variants'][0]['id'] + '.html')
                original = page.read_text(encoding='utf-8')
                parsed = self.evidence.PageParser(original)
                self.assertFalse(any(attrs.get('id') == 'responsive-toggle' for tag, attrs in parsed.nodes))
                self.assertTrue(any(attrs.get('id') == 'toggle-tab' for tag, attrs in parsed.nodes) if mode == 'app-nav' else any(attrs.get('id') == 'continue' for tag, attrs in parsed.nodes))
                attacks = [
                    ('<style>.caustic-veil{background:repeating-linear-gradient(blue,white);filter:url(#apple-liquid-glass)}</style>', 'forbidden caustic-veil'),
                    ('<div class="ruler" style="width:28px;height:28px;border:1px dashed">debug</div>', 'forbidden debug ruler'),
                    ('<style>:root{--stripe:repeating-linear-gradient(blue,white)} .veil{background:var(--stripe);filter:url(#apple-liquid-glass)}</style>', 'forbidden refracted striped overlay'),
                    ('<div class="caustic-veil" style="background:repeating-linear-gradient(blue,white)"></div>', 'forbidden caustic-veil'),
                    ('<button>Active</button><button>Matte</button>', 'forbidden Active / Matte'),
                    ('<button id="responsive-toggle">Mobile</button>', 'duplicate inner gallery control'),
                ]
                for extra, message in attacks:
                    page.write_text(original.replace('</body>', extra + '</body>'), encoding='utf-8')
                    errors, _ = self.evidence.gallery_errors(gallery, manifest)
                    self.assertTrue(any(message in e for e in errors), errors)
                    self.assertTrue(any('canonical renderer' in e for e in errors), errors)
                page.write_text(original + '<link rel="stylesheet" href="navigation.css">', encoding='utf-8')
                (gallery / 'navigation.css').write_text('@import url("nested.css");', encoding='utf-8')
                (gallery / 'nested.css').write_text('.caustic-veil {background:repeating-linear-gradient(blue,white)} .ruler{width:28px;height:28px;border:1px dashed}', encoding='utf-8')
                errors, _ = self.evidence.gallery_errors(gallery, manifest)
                self.assertTrue(any('nested.css' in e and 'forbidden' in e for e in errors), errors)
                (gallery / 'navigation.css').unlink(); (gallery / 'nested.css').unlink()
                page.write_text(original.replace('</body>', '<p>Never use .ruler, Active / Matte, or .caustic-veil repeating-linear-gradient.</p></body>'), encoding='utf-8')
                self.assertEqual(self.evidence.rendered_gallery_errors(gallery), [])
                page.write_text(original, encoding='utf-8')
                self.assertEqual(self.evidence.gallery_errors(gallery, manifest)[0], [])


class MultiplatformGalleryRegressionTests(unittest.TestCase):
    def test_all_platform_modes_render_canonical_live_bezels(self):
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            env = dict(os.environ, HOME=directory)
            for mode in ('screen', 'app-nav'):
                for requested in ('mobile', 'desktop', 'macos', 'web'):
                    result = run('scaffold-gallery', '--goal', f'{mode}-{requested}', '--round', '1', '--platform', requested, '--mode', mode, *(['--count', '10'] if mode == 'screen' else []), '--no-blog-mount', env=env)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    gallery = Path(json.loads(result.stdout)['gallery'])
                    html = (gallery / 'index.html').read_text(encoding='utf-8')
                    expected = 11 if mode == 'screen' else 5
                    from html.parser import HTMLParser
                    class Structure(HTMLParser):
                        def __init__(self):
                            super().__init__(); self.stack = []; self.frames = []; self.controls = []
                        def handle_starttag(self, tag, attrs):
                            attrs = dict(attrs)
                            if tag == 'iframe': self.frames.append((attrs, list(self.stack)))
                            if tag in {'input', 'textarea'}: self.controls.append((tag, attrs, list(self.stack)))
                            if tag not in {'input', 'meta', 'link', 'br', 'img'}: self.stack.append((tag, attrs))
                        def handle_endtag(self, tag):
                            for i in range(len(self.stack) - 1, -1, -1):
                                if self.stack[i][0] == tag:
                                    self.stack = self.stack[:i]; break
                    parsed = Structure(); parsed.feed(html)
                    self.assertEqual(len(parsed.frames), expected)
                    frame_mode = 'macos' if requested in {'desktop', 'macos'} else requested
                    for attrs, parents in parsed.frames:
                        bezel = next(a for t, a in parents if 'device-bezel' in a.get('class', '').split())
                        self.assertEqual(bezel['data-frame-mode'], frame_mode)
                        self.assertEqual(attrs['loading'], 'eager')
                        self.assertTrue(attrs['src'].endswith('.html'))
                    for tag, attrs, parents in parsed.controls:
                        self.assertFalse(any('current-card' in a.get('class', '') for t, a in parents))
                    self.assertEqual(sum(tag == 'textarea' for tag, _, _ in parsed.controls), expected)  # candidates + summary
                    self.assertEqual(sum(a.get('type') == 'radio' for _, a, _ in parsed.controls), expected - 1)
                    self.assertEqual(html.count('class="device-titlebar"'), 0 if frame_mode != 'macos' else expected)
                    self.assertIn('data-theme="dark"', html); self.assertIn('copy-summary', html)
                    gate = _inprocess_gallery_gate(gallery, platform='desktop' if requested == 'macos' else requested)
                    self.assertEqual(gate.returncode, 0, gate.stdout)

    def test_blog_same_round_categories_and_corrupt_sibling_are_safe(self):
        import shutil
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            env = dict(os.environ, HOME=directory)
            blog = Path(directory) / 'blog'
            handoff = Path(directory) / 'Development/handoff/mounted-blog'
            for category in ('old', 'A', 'B'):
                if category == 'A':
                    # The prior category remains mounted but is absent from local handoff.
                    shutil.rmtree(handoff / 'r1-old')
                    for parent in (handoff, blog / 'demos/mounted-blog'):
                        bad = parent / 'r9-bad'
                        bad.mkdir(parents=True)
                        (bad / 'manifest.json').write_text('{broken', encoding='utf-8')
                        unsafe = parent / 'r8-unsafe'
                        unsafe.mkdir()
                        (unsafe / 'manifest.json').write_text('[1,2]', encoding='utf-8')
                result = run('scaffold-gallery', '--goal', 'mounted-blog', '--round', '1',
                             '--category', category, '--platform', 'mobile', '--blog-repo', str(blog), env=env)
                self.assertEqual(result.returncode, 0, result.stderr)
            blog_root = blog / 'demos/mounted-blog'
            for category in ('old', 'A', 'B'):
                self.assertTrue((blog_root / f'r1-{category}/manifest.json').is_file())
            mounted = (blog_root / 'index.html').read_text(encoding='utf-8')
            local = (handoff / 'index.html').read_text(encoding='utf-8')
            self.assertIn('src="r1-old/v01.html"', mounted)
            self.assertNotIn('src="r1-old/v01.html"', local)
            for text in (mounted, local):
                self.assertIn('src="r1-A/v01.html"', text)
                self.assertIn('src="r1-B/v01.html"', text)
                self.assertNotIn('http-equiv="refresh"', text)
                self.assertNotIn('r9-bad/', text)
                self.assertNotIn('r8-unsafe/', text)

    def test_shared_runtime_state_and_geometry_equations(self):
        result = subprocess.run(['node', str(SCRIPT.with_name('gallery_chooser_test.cjs'))],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_category_portal_and_cleanup_preserve_rounds(self):
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            env = dict(os.environ, HOME=directory)
            for round_number, category in ((1, 'A'), (2, 'B')):
                result = run('scaffold-gallery', '--goal', 'portal-regression', '--round', str(round_number), '--category', category, '--platform', 'web', '--count', '10', '--category-title', category, '--no-blog-mount', env=env)
                self.assertEqual(result.returncode, 0, result.stderr)
            root = Path(directory) / 'Development/handoff/portal-regression'
            portal = (root / 'index.html').read_text(encoding='utf-8')
            self.assertGreaterEqual(portal.count('data-group-filter'), 3)
            self.assertGreaterEqual(portal.count('data-frame-mode'), 20)
            self.assertIn('design-gallery:${goal}', portal); self.assertIn('localStorage', portal)
            receipt = run('cleanup-demo', '--goal', 'portal-regression', '--handoff-root', str(Path(directory) / 'Development/handoff'), '--dry-run', env=env)
            self.assertEqual(receipt.returncode, 0, receipt.stderr)
            self.assertEqual(len(json.loads(receipt.stdout)['removed_handoff_rounds']), 2)
            (root / 'receipts').mkdir()
            (root / 'receipts/keep.json').write_text('{}', encoding='utf-8')
            cleaned = run('cleanup-demo', '--goal', 'portal-regression', '--handoff-root', str(root.parent), env=env)
            self.assertEqual(cleaned.returncode, 0, cleaned.stderr)
            self.assertFalse((root / 'index.html').exists())
            self.assertFalse((root / 'r1-A').exists())
            self.assertFalse((root / 'r2-B').exists())
            self.assertTrue((root / 'receipts/keep.json').is_file())

    def test_hub_breadcrumbs_telemetry_and_cleanup_are_canonical(self):
        import shutil
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            env = dict(os.environ, HOME=directory)
            blog = Path(directory) / 'blog'
            result = run('scaffold-gallery', '--goal', 'hub-contract', '--round', '1', '--category', 'first', '--platform', 'web', '--count', '10', '--blog-repo', str(blog), env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            result = run('scaffold-gallery', '--goal', 'hub-contract', '--round', '2', '--category', 'second', '--platform', 'web', '--count', '10', '--blog-repo', str(blog), env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            portal = (blog / 'demos/hub-contract/index.html').read_text(encoding='utf-8')
            round_index = (blog / 'demos/hub-contract/r1-first/index.html')
            self.assertIn('href="../index.html"', round_index.read_text(encoding='utf-8'))
            self.assertIn('href="/"', portal); self.assertIn('href="/demos/"', portal)
            self.assertIn('data-group-filter="first" aria-pressed="true"', portal)
            self.assertIn('data-group-filter="all" aria-pressed="false"', portal)
            self.assertGreaterEqual(portal.count('hidden aria-hidden="true"'), 10)
            hub = (blog / 'demos/index.html').read_text(encoding='utf-8')
            for token in (
                'data-demo-goal="hub-contract"', 'data-copy-goal="hub-contract"', 'copy-all-demos-summary',
                'localStorage', 'NOTES:', 'aidash-cards-r2:', "parts[0] === 'selection'", "parts[0] === 'star'", "parts[0] === 'note'",
                '--paper: #f5f5f0', '--accent: #31694b', '--paper: #171b18', '--accent: #a2cbae',
                'lp<span>.</span>', 'An engineering notebook', '<select id="theme">',
            ):
                self.assertIn(token, hub)
            for token in (
                '--paper: #f5f5f0', '--accent: #31694b', '--paper: #171b18', '--accent: #a2cbae',
                'lp<span>.</span>', 'An engineering notebook', '<select id="theme">',
            ):
                self.assertIn(token, portal)
                self.assertIn(token, round_index.read_text(encoding='utf-8'))
            cleanup = run('cleanup-demo', '--goal', 'hub-contract', '--handoff-root', str(Path(directory) / 'Development/handoff'), '--blog-repo', str(blog), env=env)
            self.assertEqual(cleanup.returncode, 0, cleanup.stderr)
            self.assertNotIn('hub-contract', (blog / 'demos/index.html').read_text(encoding='utf-8'))
            self.assertFalse((blog / 'demos/hub-contract').exists())

    def test_portal_gate_rejects_summary_and_hiding_mutations(self):
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            root = Path(directory); (root / 'index.html').write_text('<main><nav class="gallery-breadcrumbs"><a href="/demos/">Demos</a></nav><button id="copy-summary">Copy</button><p id="selection-telemetry"></p><article class="variant-card" data-group="a" data-select data-star data-note aria-hidden="true"></article><article class="variant-card" data-group="b" hidden aria-hidden="true"></article><script>const text="SELECT:";</script></main>', encoding='utf-8')
            errors = EVIDENCE.portal_errors(root)
            self.assertTrue(any('summary' in error for error in errors)); self.assertTrue(any('hidden' in error for error in errors))

    def test_category_path_rejects_before_writes_and_title_is_inert(self):
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            env = dict(os.environ, HOME=directory)
            base = ['scaffold-gallery', '--goal', 'safe-category', '--round', '1', '--platform', 'mobile', '--no-blog-mount']
            for category in ('../escape', 'A/B', 'A" onmouseover="alert(1)', '..'):
                result = run(*base, '--category', category, env=env)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse((Path(directory) / 'Development/handoff/safe-category').exists())
            title = '</script><img src=x onerror=alert(1)>'
            result = run(*base, '--category', 'A', '--category-title', title, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            root = Path(directory) / 'Development/handoff/safe-category'
            portal = (root / 'index.html').read_text(encoding='utf-8')
            self.assertNotIn(title, portal)
            self.assertIn('&lt;/script&gt;&lt;img', portal)
            self.assertEqual(portal.count('</script>'), 2)


class PreviewSelectionResetTests(unittest.TestCase):
    def test_reset_and_check_preview_selection_archives_and_clears_state(self):
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            receipts = Path(directory) / "fin-4goals-r2" / "receipts"
            receipts.mkdir(parents=True)
            selection = receipts / "preview-selection.json"
            selection.write_text(json.dumps({
                "schema": 1, "appearance": "dark", "allExpanded": True, "speedMultiplier": 1,
                "selectedVariantID": "v02", "starredVariantIDs": ["v01", "v04"],
                "notesByVariant": {"v02": "Keep compact split header"},
                "variants": {"v02": {"variantID": "v02", "isSelected": True, "isStarred": False, "notes": "Keep"}},
            }, indent=2), encoding="utf-8")

            stale_check = run("check-preview-selection", "--file", str(selection))
            self.assertEqual(stale_check.returncode, 2)
            stale_report = json.loads(stale_check.stderr)
            self.assertFalse(stale_report["ok"])
            for v in ("stale_selectedVariantID:v02", "stale_or_invalid_starredVariantIDs", "stale_or_invalid_notesByVariant"):
                self.assertIn(v, stale_report["violations"])

            reset_res = run("reset-preview-selection", "--receipts-dir", str(receipts))
            self.assertEqual(reset_res.returncode, 0, reset_res.stderr)
            reset_payload = json.loads(reset_res.stdout)
            self.assertTrue(reset_payload["ok"] and reset_payload["archived"])
            self.assertEqual(reset_payload["round"], 2)

            archive = receipts / "preview-selection-r2.json"
            self.assertTrue(archive.is_file())
            archived_data = json.loads(archive.read_text(encoding="utf-8"))
            self.assertEqual((archived_data["selectedVariantID"], archived_data["starredVariantIDs"]), ("v02", ["v01", "v04"]))

            clean_data = json.loads(selection.read_text(encoding="utf-8"))
            self.assertEqual((clean_data["selectedVariantID"], clean_data["starredVariantIDs"], clean_data["notesByVariant"], clean_data["variants"], clean_data["appearance"]), ("", [], {}, {}, "dark"))

            clean_check = run("check-preview-selection", "--file", str(selection), "--require-archive")
            self.assertEqual(clean_check.returncode, 0, clean_check.stderr)
            self.assertTrue(json.loads(clean_check.stdout)["ok"])

            selection.write_text(json.dumps({"schema": 1, "selectedVariantID": "v03", "starredVariantIDs": [], "notesByVariant": {}}), encoding="utf-8")
            next_reset = run("reset-preview-selection", "--receipts-dir", str(receipts))
            self.assertEqual(next_reset.returncode, 0, next_reset.stderr)
            self.assertEqual(json.loads(next_reset.stdout)["round"], 3)
            self.assertTrue((receipts / "preview-selection-r3.json").is_file())

    def test_measure_palette_hue_independence_and_secondary_contrast_advisories(self):
        bal = json.loads(run("--measure-palette", "#FAF8F5:60,#E2DDD3:30,#1E7A46:10").stdout)
        self.assertTrue(bal["ok"] and bal["material_separation"]["hue_independent"] and bal["material_separation"]["secondary_contrast_ok"])
        self.assertEqual((bal["measured_ratio"], bal["sample_coverage_pct"], bal["advisories"]), ("60:30:10", 100.0, []))
        soup = json.loads(run("measure-palette", "#E6F4EA:60,#81C995:30,#137333:10").stdout)
        self.assertFalse(soup["material_separation"]["hue_independent"])
        self.assertIn("palette-monochrome-tint-soup", [a["code"] for a in soup["advisories"]])
        miss = json.loads(run("--measure-palette", "#ECECEC:90,#1E7A46:10").stdout)
        self.assertFalse(miss["material_separation"]["secondary_contrast_ok"])
        self.assertIn("palette-missing-secondary-contrast", [a["code"] for a in miss["advisories"]])
        flat = json.loads(run("--measure-palette", "#ECECEC:60,#E6E6E6:30,#1E7A46:10").stdout)
        self.assertFalse(flat["material_separation"]["secondary_contrast_ok"])
        self.assertIn("palette-missing-secondary-contrast", [a["code"] for a in flat["advisories"]])
        partial = json.loads(run("--measure-palette", "#FAF8F5:30,#E2DDD3:15,#1E7A46:5").stdout)
        self.assertEqual(partial["sample_coverage_pct"], 50.0)
        self.assertEqual(partial["measured_percentages"], {"canvas": 30.0, "structure": 15.0, "single_accent": 5.0})
        self.assertEqual(partial["measured_ratio"], "30:15:5")
        self.assertIn("palette-partial-sample-coverage", [a["code"] for a in partial["advisories"]])

    def test_png_all_five_scanline_filters_and_swift_subprocess_timeouts(self):
        def encode_png(rows_rgba, filter_types, color_type=6):
            bpp = 3 if color_type == 2 else 4
            width, height = len(rows_rgba[0]), len(rows_rgba)
            prior = bytearray(width * bpp)
            encoded = bytearray()
            for y, pixels in enumerate(rows_rgba):
                ft = filter_types[y % len(filter_types)]
                raw = bytearray()
                for r, g, b, a in pixels:
                    raw.extend((r, g, b) if bpp == 3 else (r, g, b, a))
                filt = bytearray(len(raw))
                for i, val in enumerate(raw):
                    left = raw[i - bpp] if i >= bpp else 0
                    up = prior[i]
                    ul = prior[i - bpp] if i >= bpp else 0
                    if ft == 0:
                        pred = 0
                    elif ft == 1:
                        pred = left
                    elif ft == 2:
                        pred = up
                    elif ft == 3:
                        pred = (left + up) >> 1
                    else:
                        p = left + up - ul
                        pa, pb, pc = abs(p - left), abs(p - up), abs(p - ul)
                        pred = left if (pa <= pb and pa <= pc) else (up if pb <= pc else ul)
                    filt[i] = (val - pred) & 255
                encoded.append(ft)
                encoded.extend(filt)
                prior = raw
            chunk = lambda k, d: struct.pack(">I", len(d)) + k + d + struct.pack(">I", zlib.crc32(k + d) & 0xFFFFFFFF)
            ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
            return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(encoded))) + chunk(b"IEND", b"")

        canvas, struct_c, accent = (0xF8, 0xF4, 0xEC, 0xFF), (0x24, 0x28, 0x20, 0xFF), (0xC8, 0x4C, 0x30, 0xFF)
        rows = [[canvas] * 6 + [struct_c] * 3 + [accent] for _ in range(10)]
        with tempfile.TemporaryDirectory(dir=TEMP_DIR_ROOT) as directory:
            for color_type in (2, 6):
                for ft_list in ([0], [1], [2], [3], [4], [0, 1, 2, 3, 4]):
                    img = Path(directory) / f"f_{color_type}_{'_'.join(map(str, ft_list))}.png"
                    img.write_bytes(encode_png(rows, ft_list, color_type=color_type))
                    swatches = DESIGN_CATALOG._parse_png_palette(img, top=6)
                    self.assertEqual(swatches, [{"hex": "#F8F4EC", "pct": 60.0}, {"hex": "#242820", "pct": 30.0}, {"hex": "#C84C30", "pct": 10.0}])
            mixed_png = Path(directory) / "mixed.png"
            mixed_png.write_bytes(encode_png(rows, [1, 2, 3, 4, 0], color_type=6))
            seen_timeouts = []
            def timeout_runner(cmd, **kw):
                seen_timeouts.append(kw.get("timeout"))
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=kw["timeout"])
            with self.assertRaises(ValueError):
                DESIGN_CATALOG.ocr_image(mixed_png, runner=timeout_runner)
            fallback = DESIGN_CATALOG.measure_image_palette(mixed_png, runner=timeout_runner)
            self.assertEqual(seen_timeouts, [30, 30])
            self.assertEqual(fallback[0], {"hex": "#F8F4EC", "pct": 60.0})

    def test_positive_and_counter_case_replay_remotion_video_pointer_and_cli_aliases(self):
        # Positive Case Replay: CLI aliases (-q, -k, --platform ios/macos, --surface video)
        pos_q = run("-q", "filter", "-k", "2", "--platform", "ios")
        self.assertEqual(pos_q.returncode, 0, pos_q.stderr)
        q_data = json.loads(pos_q.stdout)
        self.assertTrue(q_data["ok"])
        self.assertEqual(q_data["top"], 2)

        pos_rec = run("recommend", "--platform", "macos", "--surface", "video")
        self.assertEqual(pos_rec.returncode, 0, pos_rec.stderr)
        rec_data = json.loads(pos_rec.stdout)
        self.assertIn("recommendations", rec_data)

        # Counter-Case Replay: runtime error (exit=1) and CLI argument error (exit=2) emit self-disclosing pointer to remotion-video.md
        err_runtime = run("record-use", "--id", "T-999", "--context", "video-check")
        self.assertEqual(err_runtime.returncode, 1)
        self.assertIn("skills/design-studio/references/remotion-video.md", err_runtime.stderr)
        self.assertIn("skills/design-studio/references/toolchain-20-matrix.md", err_runtime.stderr)

        err_cli = run("--unknown-video-flag")
        self.assertEqual(err_cli.returncode, 2)
        self.assertIn("skills/design-studio/references/remotion-video.md", err_cli.stderr)

    def test_taste_evolution_loop_jev_score_criteria_and_normalization(self):
        spec = importlib.util.spec_from_file_location("design_studio_taste_loop", SCRIPT.with_name("taste_evolution_loop.py"))
        taste = importlib.util.module_from_spec(spec); sys.modules[spec.name] = taste; spec.loader.exec_module(taste)
        calls = []
        fake_jev = lambda **kw: calls.append(kw) or {"answers": {"promotion": {"choice": "PROMOTE_POSITIVE_ARCHETYPE"}, "confidence": {"noul": 0.9}, "score": {"score": 3}}}
        harvested = {"positive_preferences": [{"kind": "note", "variant_id": "v01", "text": "compact hierarchy", "count": 2, "sources": []}], "rejections": [], "visual_tracebacks": []}
        clustered = taste.cluster(harvested, jev_fn=fake_jev)
        self.assertEqual((calls[0]["questions"]["score"]["type"], calls[0]["questions"]["score"]["criteria"]), ("score", ["none", "low", "medium", "high"]))
        self.assertEqual(clustered["candidates"][0]["decision"]["score"], 1.0)
        for raw, exp in [(0, 0.0), (1, round(1 / 3, 6)), (2, round(2 / 3, 6)), (3, 1.0), (1.5, 0.5), (0.8, 0.8)]:
            m = {"default": {"answers": {"promotion": {"choice": "PROMOTE_POSITIVE_ARCHETYPE"}, "confidence": {"noul": 0.9}, "score": {"score": raw}}}}
            self.assertEqual(taste.cluster(harvested, mock_jev_json=m)["candidates"][0]["decision"]["score"], exp)
        for bad in (-0.1, 3.1, 4, True):
            with self.assertRaises(ValueError): taste.cluster(harvested, mock_jev_json={"default": {"answers": {"promotion": {"choice": "PROMOTE_POSITIVE_ARCHETYPE"}, "confidence": {"noul": 0.9}, "score": {"score": bad}}}})


if __name__ == "__main__":
    unittest.main()
