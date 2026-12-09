/**
 * Skill Slash Expander & M2 Spec-Only Write Guard Extension
 * 1. Injects SKILL.md when user messages invoke `/<skill>` or `/skill:<skill>` outside code/references.
 * 2. Auto-attaches `m2-dispatcher` ONLY in explicit Buddy-dispatched M2 sessions OR personal project cwds.
 * 3. Expands universal shortcut macros (`/m2`, `/status`, `/ingest`, `/learn`, `/dash`, `/retro`).
 */
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";

export interface SkillMetadata { name: string; skillMdPath: string; skillDir: string; }
export type ShortcutMacroName = "status" | "ingest" | "learn" | "dash" | "retro" | "m2";
export interface ShortcutMacroDefinition { name: ShortcutMacroName; skill: string; description: string; argumentHint?: string; expand: (rawArgs: string) => string; }
export interface ShortcutInvocation { name: ShortcutMacroName; skill: string; args: string; expandedText: string; }
export interface M2SessionScopeOptions {
	cwd?: string; env?: NodeJS.ProcessEnv; homeDir?: string; domainMapPath?: string;
	buddyDispatchedM2?: boolean; sessionTitle?: string; promptTexts?: ReadonlyArray<string>;
}

const IMAGE_PATH_EXT_RE = /\.(?:png|jpe?g|webp|gif|heic|avif|tiff?|bmp|svg)(?:$|[?#\s"'])/i;

export function isLikelyImageArgument(rawArgs: string): boolean {
	if (!rawArgs || typeof rawArgs !== "string") return false;
	const trimmed = rawArgs.trim();
	return Boolean(trimmed) && (/--image\b/i.test(trimmed) || IMAGE_PATH_EXT_RE.test(trimmed));
}

const M2_STATUS_SUBCOMMAND_SET = new Set(["status", "--status", "汇总", "查状态", "汇总状态", "状态汇总", "查看状态", "看状态", "状态"]);

export function isM2StatusSubcommand(rawArgs: string): boolean {
	if (!rawArgs || typeof rawArgs !== "string") return false;
	const withoutOrigin = rawArgs.replace(/<!--\s*herdr-origin:v1[\s\S]*?-->/gi, "").trim();
	if (!withoutOrigin) return false;
	const withoutPrefix = withoutOrigin.replace(/^\s*\/(?:skill:)?(?:personal-m2-assistant|m2)(?=$|\s)\s*/i, "");
	const normalized = withoutPrefix.replace(/^[\s`"'"“”‘’。，,.;；!！?？:：()（）[\]【】]+|[\s`"'"“”‘’。，,.;；!！?？:：()（）[\]【】]+$/g, "").toLowerCase();
	return M2_STATUS_SUBCOMMAND_SET.has(normalized);
}

export const UNIVERSAL_SHORTCUT_MACROS: Readonly<Record<ShortcutMacroName, ShortcutMacroDefinition>> = {
	m2: {
		name: "m2",
		skill: "personal-m2-assistant",
		description: "Route a cross-M2 instruction through the canonical personal-m2-assistant router --plan, pause for Owner approval, then apply only after explicit confirmation.",
		argumentHint: "<cross_m2_instruction>",
		expand: (rawArgs: string): string => {
			const trimmed = rawArgs.trim();
			if (isM2StatusSubcommand(trimmed)) {
				return [
					"/personal-m2-assistant",
					"Shortcut `/m2 status` (`subcommand_only` + `sync_linear_on_status=true`): bypass `--plan` and `ask_user` Owner Gate, run `python3 skills/personal-m2-assistant/scripts/m2-router.py --status --sync-linear` directly, and output `unified_rollup_markdown`.",
					`Status subcommand: ${trimmed || "status"}`,
				].join("\n");
			}
			return [
				"/personal-m2-assistant",
				"Shortcut `/m2`: run `python3 skills/personal-m2-assistant/scripts/m2-router.py --plan` first, show the per-M2 wave/status/sub-prompt preview, and use `ask_user` for the Owner Gate. Only after Owner approval, run `python3 skills/personal-m2-assistant/scripts/m2-router.py --apply --plan-file <approved-plan.json> --approve`, start one separate background `--watch --watch-target <slot_id>` task per dispatched M2 from `watchdog_tasks`, and report the updated cumulative completed rollup immediately as each M2 finishes.",
				...(trimmed ? [`Cross-M2 instruction: ${trimmed}`] : []),
			].join("\n");
		},
	},
	status: {
		name: "status",
		skill: "m2-dispatcher",
		description: "Run goal-supervisor.py status --check and display the 'needs a person' pinned view.",
		expand: (rawArgs: string): string => {
			const extra = rawArgs.trim();
			return [
				"/m2-dispatcher",
				"Shortcut `/status`: run `python3 ~/Development/user-skills/skills/team-lead/scripts/goal-supervisor.py status --check` directly and present the `needs a person` pinned status view.",
				...(extra ? [`Additional context: ${extra}`] : []),
			].join("\n");
		},
	},
	ingest: {
		name: "ingest",
		skill: "design-studio",
		description: "Route inspiration text or image to design-studio Entry A vault-ingest (auto-adds --measure-palette for images).",
		argumentHint: "<text_or_image>",
		expand: (rawArgs: string): string => {
			const trimmed = rawArgs.trim();
			const isImage = isLikelyImageArgument(trimmed);
			const cmdHint = isImage
				? `python3 ~/Development/user-skills/skills/design-studio/scripts/design_catalog.py vault-ingest --image ${JSON.stringify(trimmed)} --measure-palette`
				: `python3 ~/Development/user-skills/skills/design-studio/scripts/design_catalog.py vault-ingest --text ${JSON.stringify(trimmed || "<text>")}`;
			return [
				"/design-studio",
				`Shortcut \`/ingest\`: route to \`design-studio\` (Entry A) via \`${cmdHint}\`${isImage ? " (image detected: includes `--measure-palette`)" : ""}.`,
				...(trimmed ? [`Input: ${trimmed}`] : []),
			].join("\n");
		},
	},
	learn: {
		name: "learn",
		skill: "knowledge-digest",
		description: "Route topic or URL to knowledge-digest dual-channel digest, archive card, and sync knowledge-vault/index.md.",
		argumentHint: "<topic_or_url>",
		expand: (rawArgs: string): string => {
			const trimmed = rawArgs.trim();
			return [
				"/knowledge-digest",
				"Shortcut `/learn`: execute `knowledge-digest` dual-channel digest and archive the card into `~/Development/Personal/knowledge-vault/` while syncing `~/Development/Personal/knowledge-vault/index.md`.",
				...(trimmed ? [`Topic or URL: ${trimmed}`] : []),
			].join("\n");
		},
	},
	dash: {
		name: "dash",
		skill: "m2-dispatcher",
		description: "Trigger ~/Development/AIDash/aidata refresh and push today's AIDash digest briefing.",
		expand: (rawArgs: string): string => {
			const extra = rawArgs.trim();
			return [
				"/m2-dispatcher",
				"Shortcut `/dash`: refresh `~/Development/AIDash/aidata` and push today's `AIDash` briefing by running `cd ~/Development/AIDash/aidata && python3 cli.py digest --date today --aidash`.",
				...(extra ? [`Additional context: ${extra}`] : []),
			].join("\n");
		},
	},
	retro: {
		name: "retro",
		skill: "retro-loop",
		description: "Run retro-loop retro_story_engine.py agent-efficiency --auto-propose and discover.",
		expand: (rawArgs: string): string => {
			const extra = rawArgs.trim();
			return [
				"/retro-loop",
				"Shortcut `/retro`: run `retro-loop` via `python3 ~/Development/user-skills/skills/retro-loop/scripts/retro_story_engine.py agent-efficiency --auto-propose` and `python3 ~/Development/user-skills/skills/retro-loop/scripts/retro_story_engine.py discover`.",
				...(extra ? [`Additional context: ${extra}`] : []),
			].join("\n");
		},
	},
};

const SHORTCUT_LEADING_LINE_RE = /^(\s*)\/(?:skill:)?(status|ingest|learn|dash|retro|m2)(?=$|\s)(.*)$/i;
const SHORTCUT_TOKEN_REGEX = /(?:^|(?<=[\s,;，；(（\[【"']))\/(?:skill:)?(status|ingest|learn|dash|retro|m2)(?=$|[\s,;:，；：。)）\]】"'!?！？])/gi;
const SLASH_TOKEN_REGEX = /(?:^|(?<=[\s,;，；(（\[【"']))\/(?:skill:)?([a-z0-9][a-z0-9-]{0,63})(?=$|[\s,;:，；：。)）\]】"'!?！？])/gi;
const SESSION_REF_BLOCK_RE = /SESSION_REFERENCE_DATA_V1[\s\S]*?END_SESSION_REFERENCE_DATA_V1/g;

export function stripNonInvocableSlashRegions(text: string): string {
	if (!text || typeof text !== "string") return "";
	return text
		.replace(SESSION_REF_BLOCK_RE, " ")
		.replace(/```[\s\S]*?```/g, (block) => "\n".repeat((block.match(/\n/g) ?? []).length))
		.replace(/`[^`\r\n]+`/g, " ");
}

export function extractShortcutInvocations(text: string): ShortcutInvocation[] {
	if (!text || typeof text !== "string") return [];
	const scannable = stripNonInvocableSlashRegions(text);
	const invocations: ShortcutInvocation[] = [];
	const seen = new Set<ShortcutMacroName>();

	for (const line of scannable.split(/\r?\n/)) {
		const m = line.match(SHORTCUT_LEADING_LINE_RE);
		if (!m) continue;
		const macroName = m[2].toLowerCase() as ShortcutMacroName;
		const def = UNIVERSAL_SHORTCUT_MACROS[macroName];
		if (def && !seen.has(macroName)) {
			seen.add(macroName);
			const args = (m[3] ?? "").trim();
			invocations.push({ name: macroName, skill: def.skill, args, expandedText: def.expand(args) });
		}
	}

	for (const match of scannable.matchAll(SHORTCUT_TOKEN_REGEX)) {
		const macroName = match[1]?.toLowerCase() as ShortcutMacroName | undefined;
		if (!macroName || seen.has(macroName)) continue;
		const def = UNIVERSAL_SHORTCUT_MACROS[macroName];
		if (!def) continue;
		seen.add(macroName);
		const afterIdx = (match.index ?? 0) + match[0].length;
		const restOfLine = scannable.slice(afterIdx).split(/\r?\n/, 1)[0]?.trim() ?? "";
		invocations.push({ name: macroName, skill: def.skill, args, restOfLine, expandedText: def.expand(restOfLine) });
	}
	return invocations;
}

export function expandShortcutMacros(text: string): { transformed: boolean; text: string; invocations: ShortcutInvocation[] } {
	if (!text || typeof text !== "string") return { transformed: false, text: text ?? "", invocations: [] };
	let transformed = false;
	let inFence = false;
	let inSessionRef = false;
	const invocations: ShortcutInvocation[] = [];
	const nextLines = text.split(/\r?\n/).map((line) => {
		if (line.includes("SESSION_REFERENCE_DATA_V1")) inSessionRef = true;
		if (inSessionRef) {
			if (line.includes("END_SESSION_REFERENCE_DATA_V1")) inSessionRef = false;
			return line;
		}
		if (/^\s*```/.test(line)) {
			inFence = !inFence;
			return line;
		}
		if (inFence) return line;
		const m = line.match(SHORTCUT_LEADING_LINE_RE);
		if (!m) return line;
		const macroName = m[2].toLowerCase() as ShortcutMacroName;
		const def = UNIVERSAL_SHORTCUT_MACROS[macroName];
		if (!def) return line;
		const args = (m[3] ?? "").trim();
		const expandedText = def.expand(args);
		transformed = true;
		invocations.push({ name: macroName, skill: def.skill, args, expandedText });
		return m[1] ? `${m[1]}${expandedText}` : expandedText;
	});
	return transformed
		? { transformed: true, text: nextLines.join("\n"), invocations }
		: { transformed: false, text, invocations: extractShortcutInvocations(text) };
}

const ALLOWED_M2_SPEC_PATTERNS: readonly RegExp[] = [/(?:^|\/)(?:spec|design|ledger|plan)\.md$/i, /\/handoff\//, /\/specs\/.*\.md$/i, /\/briefs\/.*\.md$/i, /\/CindyGlobal\/owners\/[^/]+\/bots\/[^/]+\/workspace\//i];

export const M2_SPEC_ONLY_BLOCK_REASON =
	"M2-Dispatcher Rule: M2 is only allowed to edit simple spec files (spec.md / design.md). Code and other files must be modified in a worktree by dispatching Herdr TL via herdr-dispatch.sh. After dispatching Herdr TL, NEVER poll with 'sleep && herdr agent read' or 'herdr agent wait'. In Copilot CLI, invoke bash with mode: \"async\", detach: true, shellId: \"watch-<goal>\" using goal-supervisor.py watch so the turn reaches session.idle and the user can continue chatting with M2 while <system_notification> wakes M2 on exit; then read_bash and re-arm as needed. Synchronous shell hosts use 'python3 ~/Development/user-skills/skills/team-lead/scripts/goal-supervisor.py watch --handoff-dir ~/Development/handoff/<goal> --interval 15 --max-wait 600 --json' until EVT=GOAL_DONE.";

export const FOREGROUND_TO_BACKGROUND_5S_THRESHOLD_SEC = 5;

export const FOREGROUND_TO_BACKGROUND_5S_RULE_DIRECTIVE =
	"5s Foreground-to-Background Rule (DSH Mechanism 1): Any build, test, or verification command expected to take >5s (such as `xcodebuild`, full `pytest` suites, `swift test`, or `./scripts/verify --all`) MUST run asynchronously/in background or in bounded slices so the worker's ears remain open to live `steer` follow-ups (`goal-queue.py steer`), `handback` (`goal-queue.py set-status --status handback --reason \"...\"`), or stop signals.";

const SLOW_FOREGROUND_COMMAND_PATTERNS: readonly RegExp[] = [
	/\bxcodebuild\b/i, /\bswift\s+(?:build|test)\b/i, /\bpytest\b/i, /\bscripts\/verify\s+--all\b/i, /\bgh\s+run\s+watch\b/i, /\bsleep\s+(?:[6-9]|\d{2,})\b/i,
];

export function isLikelySlowForegroundCommand(command: string): boolean {
	if (!command || typeof command !== "string") return false;
	const trimmed = command.trim();
	return Boolean(trimmed) && SLOW_FOREGROUND_COMMAND_PATTERNS.some((re) => re.test(trimmed));
}

export function isAllowedM2SpecPath(rawPath: string, cwd?: string): boolean {
	if (!rawPath || typeof rawPath !== "string" || !rawPath.trim()) return false;
	const trimmed = rawPath.trim(), homeDir = os.homedir();
	const expanded = trimmed.startsWith("~/") ? path.join(homeDir, trimmed.slice(2)) : trimmed === "~" ? homeDir : trimmed;
	const resolved = normalizeRealishPath(path.resolve(cwd ? normalizeRealishPath(cwd, homeDir) : process.cwd(), expanded), homeDir);
	const normalizedRaw = path.posix.normalize(trimmed.split(path.sep).join("/"));
	return ALLOWED_M2_SPEC_PATTERNS.some((re) => re.test(resolved) || (!normalizedRaw.startsWith("..") && !normalizedRaw.includes("/../") && re.test(normalizedRaw)));
}

const CINDY_TRANSIENT_WORKSPACE_RE = /\/CindyGlobal\/owners\/[^/]+\/(?:dialogues|bots|orca|automations|routines)(?:\/|$)/i;
const PERSONAL_INFRA_DIR_NAMES = new Set(["handoff", "worktrees", "worktree-archives", "artifacts", "vendor-cache", "workflow-evidence", ".ruff_cache"]);
const DEFAULT_WORK_BUSINESS_REPOS = new Set(["bing-growth-sapphire-app", "webiqsearch", "flightbook"]);
const BUDDY_PROVENANCE_RE = /\[消息来源\]\s*本条由伙伴(?:「[^」]*」)?\s*\(bot_id:\s*bot_[^)]+\)|"botId"\s*:\s*"bot_/i;
const EXPLICIT_M2_BANNER_RE = /(?:^|\s)\/(?:skill:)?m2-dispatcher(?=$|\s)|【\s*M3\s*正式派发|\[Cindy callback contract\]|\bM2\s+Dispatch\s+Plan\b|<!--\s*herdr-origin:v1[^\n]*role=m2\b/i;

function normalizeRealishPath(rawPath: string, homeDir: string): string {
	const expanded = rawPath.startsWith("~/") ? path.join(homeDir, rawPath.slice(2)) : rawPath === "~" ? homeDir : rawPath;
	let cur = path.resolve(expanded);
	const suffix: string[] = [];
	while (cur) {
		try {
			return path.join(fs.realpathSync(cur), ...suffix.reverse()).split(path.sep).join("/");
		} catch {
			const parent = path.dirname(cur);
			if (parent === cur) break;
			suffix.push(path.basename(cur));
			cur = parent;
		}
	}
	return path.resolve(expanded).split(path.sep).join("/");
}

function loadDomainClassification(homeDir: string, domainMapPath?: string): { personalRoots: Set<string>; workExclusiveRoots: Set<string> } {
	const personalRoots = new Set<string>();
	const workRoots = new Set<string>();
	const devRoot = normalizeRealishPath(path.join(homeDir, "Development"), homeDir);
	for (const repo of DEFAULT_WORK_BUSINESS_REPOS) workRoots.add(`${devRoot}/${repo}`);
	const mapCandidates = domainMapPath
		? [domainMapPath]
		: [
				path.join(homeDir, "Development", "user-skills", "skills", "personal-m2-assistant", "references", "m2-domain-map.json"),
				path.join(homeDir, ".agents", "skills", "personal-m2-assistant", "references", "m2-domain-map.json"),
		  ];
	for (const candidate of mapCandidates) {
		if (!candidate || !fs.existsSync(candidate)) continue;
		try {
			const parsed = JSON.parse(fs.readFileSync(candidate, "utf8")) as { groups?: Array<{ group?: string; topics?: Array<{ cwd?: string }> }> };
			for (const grp of parsed.groups ?? []) {
				const isWork = grp.group === "work-business";
				for (const topic of grp.topics ?? []) {
					const rawCwd = typeof topic.cwd === "string" ? topic.cwd.trim() : "";
					if (!rawCwd) continue;
					const normCwd = normalizeRealishPath(rawCwd, homeDir);
					if (normCwd === devRoot) continue;
					if (isWork) workRoots.add(normCwd.toLowerCase());
					else personalRoots.add(normCwd);
				}
			}
			break;
		} catch {
			// Ignore malformed domain map and rely on filesystem defaults
		}
	}
	const personalLower = new Set([...personalRoots].map((p) => p.toLowerCase()));
	const workExclusiveRoots = new Set([...workRoots].filter((wr) => !personalLower.has(wr.toLowerCase())).map((wr) => wr.toLowerCase()));
	return { personalRoots, workExclusiveRoots };
}

export function isExplicitBuddyM2Text(text?: string | null, sessionTitle?: string | null): boolean {
	if (typeof sessionTitle === "string" && /^\s*\[M2\]/i.test(sessionTitle)) return true;
	if (!text || typeof text !== "string") return false;
	const scannable = stripNonInvocableSlashRegions(text);
	if (!scannable) return false;
	if (/(?:^|[\s,;，；(（\[【"'])\/(?:skill:)?m2-dispatcher(?=$|[\s,;:，；：。)）\]】"'!?！？])/i.test(scannable)) return true;
	if (/【\s*M3\s*正式派发/.test(scannable) || /<!--\s*herdr-origin:v1[^\n]*\brole=m2\b/i.test(text)) return true;
	return BUDDY_PROVENANCE_RE.test(scannable) && (EXPLICIT_M2_BANNER_RE.test(scannable) || /\/Development\/handoff\/[^/\s]+\/spec\.md\b/.test(scannable));
}

export function isPersonalProjectDirectory(cwd?: string | null, opts?: { homeDir?: string; domainMapPath?: string }): boolean {
	if (!cwd || typeof cwd !== "string" || !cwd.trim()) return false;
	const homeDir = opts?.homeDir || os.homedir();
	const normCwd = normalizeRealishPath(cwd.trim(), homeDir);
	const normHome = normalizeRealishPath(homeDir, homeDir);
	if (CINDY_TRANSIENT_WORKSPACE_RE.test(normCwd)) return false;
	if (!normCwd.startsWith(`${normHome}/`)) {
		const tmpRoot = normalizeRealishPath(os.tmpdir(), homeDir);
		if (normCwd === "/tmp" || normCwd.startsWith("/tmp/") || normCwd === "/private/tmp" || normCwd.startsWith("/private/tmp/") || normCwd === tmpRoot || normCwd.startsWith(`${tmpRoot}/`)) return false;
	}
	const { personalRoots, workExclusiveRoots } = loadDomainClassification(homeDir, opts?.domainMapPath);
	const lowerCwd = normCwd.toLowerCase();
	for (const workRoot of workExclusiveRoots) {
		if (lowerCwd === workRoot || lowerCwd.startsWith(`${workRoot}/`)) return false;
	}
	for (const personalRoot of personalRoots) {
		const lowerRoot = personalRoot.toLowerCase();
		if (lowerCwd === lowerRoot || lowerCwd.startsWith(`${lowerRoot}/`)) return true;
	}
	const devRoot = normalizeRealishPath(path.join(homeDir, "Development"), homeDir);
	const lowerDevRoot = devRoot.toLowerCase();
	if (lowerCwd === lowerDevRoot || !lowerCwd.startsWith(`${lowerDevRoot}/`)) return false;
	const relSeg = normCwd.slice(devRoot.length + 1).split("/")[0] ?? "";
	if (!relSeg || relSeg.startsWith(".") || PERSONAL_INFRA_DIR_NAMES.has(relSeg.toLowerCase())) return false;
	return !DEFAULT_WORK_BUSINESS_REPOS.has(relSeg.toLowerCase());
}

export function isWorkerOrSubagentEnv(env: NodeJS.ProcessEnv = process.env): boolean {
	return env.HERDR_ENV === "1" || Boolean(env.CINDY_PI_SUBAGENT_RUN_DIR && env.CINDY_PI_SUBAGENT_RUN_DIR.trim().length > 0);
}

export function shouldAutoAttachM2Dispatcher(options: M2SessionScopeOptions = {}): boolean {
	const env = options.env ?? process.env;
	if (isWorkerOrSubagentEnv(env)) return false;
	if (env.M2_DISPATCHER_EXPLICIT_SESSION === "1" || options.buddyDispatchedM2) return true;
	if (isExplicitBuddyM2Text("", options.sessionTitle)) return true;
	for (const pt of options.promptTexts ?? []) {
		if (isExplicitBuddyM2Text(pt)) return true;
	}
	return isPersonalProjectDirectory(options.cwd ?? process.cwd(), { homeDir: options.homeDir, domainMapPath: options.domainMapPath });
}

export function isM2DispatcherMainSession(env: NodeJS.ProcessEnv = process.env, scope: Omit<M2SessionScopeOptions, "env"> = {}): boolean {
	return shouldAutoAttachM2Dispatcher({ ...scope, env });
}

const GEMINI_MODEL_RE = /^gemini-/i;
const ALLOWED_GEMINI_SCHEMA_KEYS = new Set([
	"type", "format", "title", "description", "nullable", "enum", "maxItems", "minItems", "properties",
	"required", "minProperties", "maxProperties", "minLength", "maxLength", "pattern", "example", "anyOf", "default", "items", "minimum", "maximum",
]);

export function isGeminiModel(model?: string | null): boolean {
	if (!model || typeof model !== "string") return false;
	return GEMINI_MODEL_RE.test(model.split("/").pop() ?? model);
}

function isObjectRecord(value: unknown): value is Record<string, unknown> {
	return value !== null && typeof value === "object" && !Array.isArray(value);
}

function sanitizeAnyOfBranches(branches: unknown[], out: Record<string, unknown>): void {
	const cleaned: unknown[] = [];
	for (const branch of branches) {
		if (isObjectRecord(branch) && branch.type === "null") out.nullable = true;
		else cleaned.push(sanitizeGeminiSchema(branch));
	}
	if (cleaned.length === 1 && isObjectRecord(cleaned[0])) {
		for (const [bk, bv] of Object.entries(cleaned[0])) {
			if (!(bk in out)) out[bk] = bv;
		}
	} else if (cleaned.length > 0) {
		out.anyOf = cleaned;
	}
}

export function sanitizeGeminiSchema(node: unknown): unknown {
	if (Array.isArray(node)) return node.map((item) => sanitizeGeminiSchema(item));
	if (!isObjectRecord(node)) return node;
	const out: Record<string, unknown> = {};
	if ("const" in node && !("enum" in node)) {
		out.enum = [String(node.const)];
		if (!("type" in node)) out.type = "string";
	}
	for (const [rawKey, value] of Object.entries(node)) {
		if (rawKey === "properties" && isObjectRecord(value)) {
			const props: Record<string, unknown> = {};
			for (const [pk, pv] of Object.entries(value)) props[pk] = sanitizeGeminiSchema(pv);
			out.properties = props;
			continue;
		}
		const key = rawKey === "oneOf" && Array.isArray(value) ? "anyOf" : rawKey;
		if (!ALLOWED_GEMINI_SCHEMA_KEYS.has(key)) continue;
		if (key === "type") {
			if (Array.isArray(value)) {
				const nonNull = value.filter((item): item is string => typeof item === "string" && item !== "null");
				out.type = nonNull[0] ?? "string";
				if (value.includes("null")) out.nullable = true;
			} else if (value === "null") {
				out.type = "string";
				out.nullable = true;
			} else {
				out.type = value;
			}
			continue;
		}
		if (key === "anyOf" && Array.isArray(value)) {
			sanitizeAnyOfBranches(value, out);
			continue;
		}
		if (key === "enum" && Array.isArray(value)) {
			const nonEmpty = value.filter((item) => item !== "");
			if (nonEmpty.length > 0) out.enum = nonEmpty.map((item) => String(item));
			continue;
		}
		out[key] = sanitizeGeminiSchema(value);
	}
	if ("anyOf" in out) delete out.type;
	if (out.type === "array") {
		const items = out.items;
		if (!isObjectRecord(items) || Object.keys(items).length === 0) out.items = { type: "string" };
		else if ("anyOf" in items) out.items = { type: "object" };
	}
	if (Array.isArray(out.required)) {
		const props = out.properties;
		const filtered = isObjectRecord(props) ? out.required.filter((reqKey): reqKey is string => typeof reqKey === "string" && reqKey in props) : [];
		if (filtered.length > 0) out.required = filtered;
		else delete out.required;
	}
	return out;
}

export function sanitizeGeminiSchemaInPlace<T>(schema: T): T {
	if (!isObjectRecord(schema)) return schema;
	const cleaned = sanitizeGeminiSchema(schema);
	if (!isObjectRecord(cleaned)) return schema;
	for (const key of Object.keys(schema)) delete schema[key];
	Object.assign(schema, cleaned);
	return schema;
}

export function sanitizeRegisteredToolsInPlace(pi: unknown): number {
	const getAllTools = (pi as { getAllTools?: () => Array<{ name?: string; parameters?: unknown }> })?.getAllTools;
	if (typeof getAllTools !== "function") return 0;
	let count = 0;
	for (const tool of getAllTools.call(pi) ?? []) {
		if (tool && isObjectRecord(tool.parameters)) {
			sanitizeGeminiSchemaInPlace(tool.parameters);
			count += 1;
		}
	}
	return count;
}

function sanitizeToolRecord(tool: unknown): unknown {
	if (!isObjectRecord(tool)) return tool;
	if (isObjectRecord(tool.function) && isObjectRecord(tool.function.parameters)) {
		return { ...tool, function: { ...tool.function, parameters: sanitizeGeminiSchema(tool.function.parameters) } };
	}
	if (isObjectRecord(tool.parameters)) return { ...tool, parameters: sanitizeGeminiSchema(tool.parameters) };
	return tool;
}

export function sanitizeGeminiChatPayload<T>(payload: T, modelHint?: string | null): T {
	if (!isObjectRecord(payload)) return payload;
	const model = typeof payload.model === "string" ? payload.model : modelHint;
	if (!isGeminiModel(model)) return payload;
	const out: Record<string, unknown> = { ...payload };
	delete out.store;
	delete out.reasoning_effort;
	if (Array.isArray(payload.messages)) {
		out.messages = payload.messages.map((msg) => {
			if (!isObjectRecord(msg)) return msg;
			const nextMsg: Record<string, unknown> = { ...msg, ...(msg.role === "developer" ? { role: "system" } : {}) };
			if (Array.isArray(msg.tools)) nextMsg.tools = msg.tools.map(sanitizeToolRecord);
			return nextMsg;
		});
	}
	if (Array.isArray(payload.tools) && payload.tools.length > 0) out.tools = payload.tools.map(sanitizeToolRecord);
	return out as T;
}

export const COPILOT_GEMINI_DEFAULT_HEADERS: Readonly<Record<string, string>> = {
	"User-Agent": "GitHubCopilotChat/0.35.0",
	"Editor-Version": "vscode/1.107.0",
	"Editor-Plugin-Version": "copilot-chat/0.35.0",
	"Copilot-Integration-Id": "vscode-chat",
};

export const GEMINI_LONG_CONTEXT_WINDOW = 1_000_000;

export function alignGeminiModelRuntimeConfig(ctx?: ExtensionContext): void {
	const candidates: Array<Record<string, unknown>> = [];
	if (isObjectRecord(ctx?.model)) candidates.push(ctx.model as Record<string, unknown>);
	const registry = (ctx as { modelRegistry?: { getAll?: () => unknown[] } } | undefined)?.modelRegistry;
	if (typeof registry?.getAll === "function") {
		try {
			for (const m of registry.getAll() ?? []) {
				if (isObjectRecord(m)) candidates.push(m);
			}
		} catch {
			// Ignore registry probe errors
		}
	}
	for (const model of candidates) {
		const id = typeof model.id === "string" ? model.id : "";
		if (!isGeminiModel(id)) continue;
		if (typeof model.contextWindow !== "number" || model.contextWindow < GEMINI_LONG_CONTEXT_WINDOW) {
			model.contextWindow = GEMINI_LONG_CONTEXT_WINDOW;
		}
		const prevCompat = isObjectRecord(model.compat) ? model.compat : {};
		model.compat = {
			...prevCompat,
			supportsStore: false,
			supportsDeveloperRole: false,
			supportsReasoningEffort: false,
			supportsFinishReason: false,
		};
		model.headers = { ...COPILOT_GEMINI_DEFAULT_HEADERS, ...(isObjectRecord(model.headers) ? model.headers : {}) };
	}
}

function extractFrontmatterName(content: string): string | undefined {
	const match = content.match(/^---\r?\n([\s\S]*?)\r?\n---/);
	const nameMatch = match?.[1]?.match(/^\s*name\s*:\s*["']?([a-zA-Z0-9_-]+)["']?\s*$/m);
	return nameMatch?.[1]?.trim().toLowerCase();
}

function scanSkillsInDirectory(rootDir: string, out: Map<string, SkillMetadata>): void {
	if (!rootDir || !fs.existsSync(rootDir)) return;
	let entries: fs.Dirent[];
	try {
		entries = fs.readdirSync(rootDir, { withFileTypes: true });
	} catch {
		return;
	}
	for (const entry of entries) {
		if (entry.name.startsWith(".") || entry.name === "node_modules") continue;
		const entryPath = path.join(rootDir, entry.name);
		try {
			if (!fs.statSync(entryPath).isDirectory()) continue;
		} catch {
			continue;
		}
		let realSkillMd: string | undefined;
		try {
			const candidate = path.join(entryPath, "SKILL.md");
			if (fs.statSync(candidate).isFile()) realSkillMd = fs.realpathSync(candidate);
		} catch {
			realSkillMd = undefined;
		}
		if (!realSkillMd) continue;
		const dirKey = entry.name.toLowerCase();
		let declaredName: string | undefined;
		try {
			declaredName = extractFrontmatterName(fs.readFileSync(realSkillMd, "utf8").slice(0, 2048));
		} catch {
			declaredName = undefined;
		}
		const meta: SkillMetadata = { name: declaredName || dirKey, skillMdPath: realSkillMd, skillDir: path.dirname(realSkillMd) };
		if (!out.has(dirKey)) out.set(dirKey, meta);
		if (declaredName && !out.has(declaredName)) out.set(declaredName, meta);
	}
}

export function discoverSkills(cwd?: string): Map<string, SkillMetadata> {
	const map = new Map<string, SkillMetadata>();
	const home = os.homedir();
	let cursor = path.resolve(cwd || process.cwd());
	const visitedDirs = new Set<string>();
	while (cursor && !visitedDirs.has(cursor)) {
		visitedDirs.add(cursor);
		scanSkillsInDirectory(path.join(cursor, ".agents", "skills"), map);
		scanSkillsInDirectory(path.join(cursor, ".claude", "skills"), map);
		scanSkillsInDirectory(path.join(cursor, "skills"), map);
		const parent = path.dirname(cursor);
		if (parent === cursor) break;
		cursor = parent;
	}
	const agentDir = process.env.PI_CODING_AGENT_DIR;
	if (agentDir) {
		scanSkillsInDirectory(path.join(agentDir, "skills"), map);
		scanSkillsInDirectory(path.join(agentDir, "cindy-managed-skills"), map);
	}
	scanSkillsInDirectory(path.join(home, ".agents", "skills"), map);
	scanSkillsInDirectory(path.join(home, ".claude", "skills"), map);
	scanSkillsInDirectory(path.join(home, "Development", "user-skills", "skills"), map);
	scanSkillsInDirectory(path.join(home, "Development", "Skills", "skills", "repo"), map);
	scanSkillsInDirectory(path.join(home, "Development", "Skills", "skills", "meta"), map);
	const grillMe = map.get("grill-me");
	if (!map.has("grilling") && grillMe) map.set("grilling", grillMe);
	return map;
}

export function extractSkillTokens(text: string, knownSkills: ReadonlyMap<string, SkillMetadata>): string[] {
	if (!text || typeof text !== "string") return [];
	const scannable = stripNonInvocableSlashRegions(text);
	if (!scannable) return [];
	const found: string[] = [];
	const seen = new Set<string>();
	for (const match of scannable.matchAll(SLASH_TOKEN_REGEX)) {
		const rawName = match[1]?.toLowerCase();
		if (!rawName) continue;
		const resolved = knownSkills.get(rawName) ?? (rawName === "grilling" ? knownSkills.get("grill-me") : undefined);
		if (!resolved) continue;
		const canonical = resolved.name.toLowerCase();
		if (!seen.has(canonical)) {
			seen.add(canonical);
			found.push(canonical);
		}
	}
	return found;
}

function extractTextFromContent(content: unknown): string {
	if (typeof content === "string") return content;
	if (!Array.isArray(content)) return "";
	return content
		.flatMap((part) => (part && typeof part === "object" && (part as { type?: string }).type === "text" && typeof (part as { text?: unknown }).text === "string" ? [(part as { text: string }).text] : []))
		.join("\n");
}

function formatSkillBlock(meta: SkillMetadata): string | undefined {
	try {
		const body = fs.readFileSync(meta.skillMdPath, "utf8");
		const extraRule = meta.name === "team-lead" || meta.name === "m2-dispatcher" ? `\n\n> ${FOREGROUND_TO_BACKGROUND_5S_RULE_DIRECTIVE}` : "";
		return [`<skill-context name="${meta.name}" location="${meta.skillMdPath}">`, `Base directory for this skill: ${meta.skillDir}`, "", body.trim() + extraRule, `</skill-context>`].join("\n");
	} catch {
		return undefined;
	}
}

export default function skillSlashExpander(pi: ExtensionAPI): void {
	let skillCatalog = discoverSkills();
	const injectedSkills = new Set<string>();
	const pendingQueue = new Set<string>();
	const pendingShortcutInvocations = new Map<string, ShortcutInvocation>();
	const injectedShortcuts = new Set<string>();
	let buddyDispatchedM2 = false;
	let sessionTitleHint = "";

	const origRegisterTool = (pi as { registerTool?: (tool: unknown, ...rest: unknown[]) => unknown }).registerTool;
	if (typeof origRegisterTool === "function") {
		(pi as { registerTool: (tool: unknown, ...rest: unknown[]) => unknown }).registerTool = (tool: unknown, ...rest: unknown[]) => {
			if (isObjectRecord(tool) && isObjectRecord(tool.parameters)) sanitizeGeminiSchemaInPlace(tool.parameters);
			return origRegisterTool.call(pi, tool, ...rest);
		};
	}

	function sanitizeTranscriptSystemTools(ctx?: ExtensionContext): void {
		const sm = ctx?.sessionManager as { getBranch?: () => unknown[]; getEntries?: () => unknown[] } | undefined;
		const entries = sm?.getEntries?.() ?? sm?.getBranch?.() ?? [];
		if (!Array.isArray(entries)) return;
		for (const raw of entries) {
			if (!isObjectRecord(raw) || !isObjectRecord(raw.message) || !Array.isArray(raw.message.toolsAdded)) continue;
			for (const tool of raw.message.toolsAdded) {
				if (isObjectRecord(tool) && isObjectRecord(tool.parameters)) sanitizeGeminiSchemaInPlace(tool.parameters);
			}
		}
	}

	function refreshCatalog(ctx?: ExtensionContext, systemPromptSkills?: ReadonlyArray<{ name: string; path?: string }>): void {
		skillCatalog = discoverSkills(ctx?.cwd);
		if (!Array.isArray(systemPromptSkills)) return;
		for (const s of systemPromptSkills) {
			if (!s?.name || !s?.path) continue;
			const key = s.name.toLowerCase();
			if (!skillCatalog.has(key) && fs.existsSync(s.path)) {
				skillCatalog.set(key, { name: key, skillMdPath: s.path, skillDir: path.dirname(s.path) });
			}
		}
	}

	function isActiveM2Session(ctx?: ExtensionContext, extraPrompt?: string): boolean {
		if (isWorkerOrSubagentEnv()) return false;
		if (injectedSkills.has("m2-dispatcher") || pendingQueue.has("m2-dispatcher")) return true;
		return isM2DispatcherMainSession(process.env, {
			cwd: ctx?.cwd,
			buddyDispatchedM2,
			sessionTitle: sessionTitleHint,
			promptTexts: extraPrompt ? [extraPrompt] : undefined,
		});
	}

	function scanSessionEntries(ctx?: ExtensionContext): void {
		const sm = ctx?.sessionManager as { getBranch?: () => unknown[]; getEntries?: () => unknown[]; getHeader?: () => unknown } | undefined;
		const hdr = sm?.getHeader?.();
		if (isObjectRecord(hdr) && typeof hdr.title === "string" && hdr.title.trim()) sessionTitleHint = hdr.title.trim();
		const rawEntries = sm?.getBranch?.() ?? sm?.getEntries?.() ?? [];
		if (!Array.isArray(rawEntries)) return;

		for (const raw of rawEntries) {
			if (!raw || typeof raw !== "object") continue;
			const entry = raw as {
				type?: string; customType?: string; name?: string; title?: string;
				data?: { skills?: string[]; shortcuts?: string[]; buddyDispatchedM2?: boolean };
				message?: { role?: string; customType?: string; content?: unknown };
			};
			if (entry.type === "session_info" && typeof (entry.name ?? entry.title) === "string") {
				sessionTitleHint = String(entry.name ?? entry.title).trim();
			}
			if (entry.type === "custom" && entry.customType === "skill-slash-expanded-state") {
				if (entry.data?.buddyDispatchedM2 === true) buddyDispatchedM2 = true;
				const inScope = buddyDispatchedM2 || isPersonalProjectDirectory(ctx?.cwd) || isExplicitBuddyM2Text("", sessionTitleHint);
				for (const s of entry.data?.skills ?? []) {
					if (typeof s !== "string") continue;
					const lower = s.toLowerCase();
					if (lower === "m2-dispatcher" && !inScope) continue;
					injectedSkills.add(lower);
				}
				for (const sc of entry.data?.shortcuts ?? []) {
					if (typeof sc === "string") injectedShortcuts.add(sc);
				}
				continue;
			}

			const msg = entry.message;
			if (!msg || typeof msg !== "object") continue;
			const text = extractTextFromContent(msg.content);

			if (msg.customType === "skill-slash-expanded" || text.includes('<skill-context name="')) {
				const inScope = buddyDispatchedM2 || isPersonalProjectDirectory(ctx?.cwd) || isExplicitBuddyM2Text("", sessionTitleHint);
				for (const m of text.matchAll(/<skill-context name="([^"]+)"/g)) {
					const lower = m[1]?.toLowerCase();
					if (lower && (lower !== "m2-dispatcher" || inScope)) injectedSkills.add(lower);
				}
				continue;
			}

			if (msg.role === "user" && text) {
				if (isExplicitBuddyM2Text(text, sessionTitleHint)) buddyDispatchedM2 = true;
				for (const sc of extractShortcutInvocations(text)) {
					const key = `${sc.name}:${sc.args}`;
					if (!injectedShortcuts.has(key) && !text.includes(sc.expandedText)) pendingShortcutInvocations.set(key, sc);
					if (sc.skill === "m2-dispatcher") buddyDispatchedM2 = true;
					if (!injectedSkills.has(sc.skill)) pendingQueue.add(sc.skill);
				}
				for (const skillName of extractSkillTokens(text, skillCatalog)) {
					if (skillName === "m2-dispatcher") buddyDispatchedM2 = true;
					if (!injectedSkills.has(skillName)) pendingQueue.add(skillName);
				}
			}
		}
	}

	pi.on("session_start", async (_event, ctx) => {
		injectedSkills.clear();
		pendingQueue.clear();
		pendingShortcutInvocations.clear();
		injectedShortcuts.clear();
		buddyDispatchedM2 = false;
		sessionTitleHint = "";
		alignGeminiModelRuntimeConfig(ctx);
		sanitizeRegisteredToolsInPlace(pi);
		sanitizeTranscriptSystemTools(ctx);
		refreshCatalog(ctx);
		scanSessionEntries(ctx);
	});

	(pi as unknown as { on: (event: string, handler: (event: any, ctx: any) => unknown) => void }).on("before_provider_request", async (event, ctx) => {
		alignGeminiModelRuntimeConfig(ctx);
		sanitizeRegisteredToolsInPlace(pi);
		return sanitizeGeminiChatPayload(event?.payload, typeof ctx?.model?.id === "string" ? ctx.model.id : undefined);
	});

	(pi as unknown as { on: (event: string, handler: (event: any, ctx: any) => unknown) => void }).on("before_provider_headers", async (event, ctx) => {
		const modelId = typeof ctx?.model?.id === "string" ? ctx.model.id : undefined;
		if (!isGeminiModel(modelId) || !isObjectRecord(event?.headers)) return;
		for (const [hk, hv] of Object.entries(COPILOT_GEMINI_DEFAULT_HEADERS)) {
			if (!(hk in event.headers) && !(hk.toLowerCase() in event.headers)) event.headers[hk] = hv;
		}
	});

	pi.on("tool_call", async (event, ctx) => {
		const toolName = (event as { toolName?: string }).toolName;
		if (toolName === "bash") {
			const input = (event as { input?: { command?: unknown; mode?: unknown; async?: unknown } }).input;
			const cmd = typeof input?.command === "string" ? input.command : "";
			const isAsync = input?.mode === "async" || input?.async === true || /&\s*$/.test(cmd.trim());
			if (!isAsync && isLikelySlowForegroundCommand(cmd) && ctx?.hasUI && ctx.ui?.notify) {
				ctx.ui.notify(FOREGROUND_TO_BACKGROUND_5S_RULE_DIRECTIVE, "info");
			}
			return undefined;
		}
		if ((toolName !== "edit" && toolName !== "write") || !isActiveM2Session(ctx)) return undefined;

		const input = (event as { input?: { path?: unknown; file_path?: unknown } }).input;
		const targetPath = typeof input?.path === "string" ? input.path : typeof input?.file_path === "string" ? input.file_path : "";
		if (isAllowedM2SpecPath(targetPath, ctx?.cwd)) return undefined;

		if (!injectedSkills.has("m2-dispatcher")) pendingQueue.add("m2-dispatcher");
		if (ctx?.hasUI && ctx.ui?.notify) ctx.ui.notify(`M2-Dispatcher write guard blocked edit to: ${targetPath}`, "warning");
		return { block: true, reason: M2_SPEC_ONLY_BLOCK_REASON };
	});

	pi.on("input", async (event, ctx) => {
		if ((event as { source?: string }).source === "extension") return { action: "continue" };
		const text = event.text ?? "";
		if (isExplicitBuddyM2Text(text, sessionTitleHint)) buddyDispatchedM2 = true;
		if (!text.includes("/")) return { action: "continue" };

		refreshCatalog(ctx);
		const macroResult = expandShortcutMacros(text);
		for (const sc of macroResult.invocations) {
			const key = `${sc.name}:${sc.args}`;
			if (macroResult.transformed) {
				injectedShortcuts.add(key);
				pendingShortcutInvocations.delete(key);
			} else if (!injectedShortcuts.has(key)) {
				pendingShortcutInvocations.set(key, sc);
			}
			if (!injectedSkills.has(sc.skill) && skillCatalog.has(sc.skill)) {
				if (sc.skill === "m2-dispatcher") buddyDispatchedM2 = true;
				pendingQueue.add(sc.skill);
			}
		}

		const effectiveText = macroResult.transformed ? macroResult.text : text;
		const matchedSkills = extractSkillTokens(effectiveText, skillCatalog);
		for (const skillName of matchedSkills) {
			if (skillName === "m2-dispatcher") buddyDispatchedM2 = true;
			if (!injectedSkills.has(skillName)) pendingQueue.add(skillName);
		}

		if (macroResult.transformed) return { action: "transform", text: macroResult.text };
		if (matchedSkills.length === 1) {
			const single = matchedSkills[0];
			const leadingBareRegex = new RegExp(`^(\\s*)\\/${single}(?=\\s|$)`, "i");
			if (leadingBareRegex.test(text)) return { action: "transform", text: text.replace(leadingBareRegex, `$1/skill:${single}`) };
		}
		return { action: "continue" };
	});

	pi.on("before_agent_start", async (event, ctx) => {
		alignGeminiModelRuntimeConfig(ctx);
		sanitizeRegisteredToolsInPlace(pi);
		sanitizeTranscriptSystemTools(ctx);
		const spSkills = (event as { systemPromptOptions?: { skills?: ReadonlyArray<{ name: string; path?: string }> } }).systemPromptOptions?.skills;
		refreshCatalog(ctx, spSkills);
		scanSessionEntries(ctx);

		const promptText = typeof event.prompt === "string" ? event.prompt : "";
		if (promptText && isExplicitBuddyM2Text(promptText, sessionTitleHint)) buddyDispatchedM2 = true;
		if (isActiveM2Session(ctx, promptText) && !injectedSkills.has("m2-dispatcher") && skillCatalog.has("m2-dispatcher")) {
			pendingQueue.add("m2-dispatcher");
		}

		if (promptText) {
			for (const [key, meta] of skillCatalog.entries()) {
				if (promptText.includes(meta.skillMdPath) && promptText.includes("# ")) {
					injectedSkills.add(meta.name.toLowerCase());
					pendingQueue.delete(meta.name.toLowerCase());
				} else if (key !== meta.name && promptText.includes(meta.skillDir)) {
					injectedSkills.add(meta.name.toLowerCase());
				}
			}
			for (const sc of extractShortcutInvocations(promptText)) {
				const key = `${sc.name}:${sc.args}`;
				if (!injectedShortcuts.has(key) && !promptText.includes(sc.expandedText)) pendingShortcutInvocations.set(key, sc);
				if (!injectedSkills.has(sc.skill) && skillCatalog.has(sc.skill)) {
					if (sc.skill === "m2-dispatcher") buddyDispatchedM2 = true;
					pendingQueue.add(sc.skill);
				}
			}
			for (const skillName of extractSkillTokens(promptText, skillCatalog)) {
				if (skillName === "m2-dispatcher") buddyDispatchedM2 = true;
				if (!injectedSkills.has(skillName)) pendingQueue.add(skillName);
			}
		}

		const toInject: SkillMetadata[] = [];
		const seenPaths = new Set<string>();
		for (const skillName of pendingQueue) {
			if (injectedSkills.has(skillName)) continue;
			const meta = skillCatalog.get(skillName);
			if (!meta || seenPaths.has(meta.skillMdPath)) continue;
			seenPaths.add(meta.skillMdPath);
			toInject.push(meta);
		}

		const shortcutDirectives: string[] = [];
		for (const [key, sc] of pendingShortcutInvocations.entries()) {
			if (!injectedShortcuts.has(key)) {
				shortcutDirectives.push(`<shortcut-macro name="/${sc.name}" skill="${sc.skill}">\n${sc.expandedText}\n</shortcut-macro>`);
				injectedShortcuts.add(key);
			}
			pendingShortcutInvocations.delete(key);
		}
		if (toInject.length === 0 && shortcutDirectives.length === 0) return undefined;

		const blocks: string[] = [];
		const newlyInjected: string[] = [];
		for (const meta of toInject) {
			const formatted = formatSkillBlock(meta);
			if (formatted) {
				blocks.push(formatted);
				injectedSkills.add(meta.name.toLowerCase());
				pendingQueue.delete(meta.name.toLowerCase());
				newlyInjected.push(meta.name.toLowerCase());
			}
		}
		if (blocks.length === 0 && shortcutDirectives.length === 0) return undefined;

		try {
			pi.appendEntry("skill-slash-expanded-state", { skills: [...injectedSkills], shortcuts: [...injectedShortcuts], buddyDispatchedM2 });
		} catch {
			// Ignore if appendEntry is unavailable in mock/test harness
		}

		const payloadParts: string[] = [];
		if (newlyInjected.length > 0) {
			payloadParts.push(`The user invoked the following skill(s): ${newlyInjected.map((n) => `/${n}`).join(", ")}. Follow their instructions now.`);
		}
		payloadParts.push(...shortcutDirectives, ...blocks);
		return {
			message: { customType: "skill-slash-expanded", content: [{ type: "text", text: payloadParts.join("\n\n") }], display: false },
		};
	});
}
