// A task's worktree for the web app's side panel (2.1's Files, Diff and Pull request), read only: git and gh on the
// task's machine through herdr-core, with the shared core's rules (core/worktree.js: the fork point, the changed
// files, gh's checks), as the window's Changes and Pull request read them. The task's record names the folder; a
// page names only a view and a path inside it.
import type { Hub } from "./hub.ts";
import * as W from "../core/worktree.js";
import type { Diff, DiffFile, FileText, Patch, PullRequest, TreeFiles } from "../web/shared/types.ts";

const { READ, against, changedFiles, prOf, VIEW_WORDS, LIST_DIR, dirEntries, MARK_ARGS, markOf, PER_FOLDER } = W as any;
import { HOME } from "./paths.ts";

export type Where = { folder: string; machine: string | null; base?: string | null; start?: string | null; branch?: string | null; prEnded?: boolean; pr?: { number: number; repo?: string; closed?: boolean } | null };

// The scheduler also refreshes PRs every minute. Share pending and completed reads across worktrees, not machines.
const PR_REFRESH = 60_000;
type Runner = (argv: string[], cwd?: string) => Promise<{ code: number; stdout: string; stderr: string }>;
const prCache = new WeakMap<Hub, Map<string, { expires: number; result: Promise<any> }>>();
const pending = new WeakMap<Hub, Map<string, Map<number, (row: any) => void>>>();
const PR_BATCH = 20;
const NO_CHECKS = "GitHub's checks could not all be read.";
const OPEN_PULLS = `query($owner: String!, $name: String!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: [OPEN], first: 100, after: $endCursor) {
      pageInfo { endCursor hasNextPage }
      nodes { number state headRefName baseRefName isCrossRepository }
    }
  }
}`;
const PR_FIELDS = `number title state isDraft url headRefName baseRefName isCrossRepository additions deletions changedFiles
  statusCheckRollup { contexts(first: 100) { totalCount nodes {
    __typename
    ... on StatusContext { context state targetUrl }
    ... on CheckRun { name status conclusion detailsUrl checkSuite { workflowRun { workflow { name } } } }
  } } }`;

function cached<T>(hub: Hub, key: string, run: () => Promise<T>): Promise<T> {
  let cache = prCache.get(hub);
  if (!cache) prCache.set(hub, cache = new Map());
  const now = Date.now();
  for (const [k, read] of cache) if (read.expires <= now) cache.delete(k);
  const existing = cache.get(key);
  if (existing) return existing.result;
  const read = { expires: Infinity, result: run() };
  cache.set(key, read);
  // Share failures too, rather than fanning out during an outage.
  const expire = () => { read.expires = Date.now() + PR_REFRESH; };
  void read.result.then(expire, expire);
  return read.result;
}

function graphql(sh: Runner, repo: string, text: string, pages = false) {
  const [owner, name] = repo.split("/");
  // The repository is explicit. A missing first requester's worktree must not poison its siblings' batch.
  return sh(["gh", "api", "graphql", ...(pages ? ["--paginate", "--slurp"] : []),
    "-f", "owner=" + owner, "-f", "name=" + name, "-f", "query=" + text], "/");
}

function ghError(r: Awaited<ReturnType<Runner>>) {
  return (r.stderr || r.stdout).trim().split("\n")[0] || "GitHub didn't answer.";
}

async function openPulls(repo: string, sh: Runner) {
  const r = await graphql(sh, repo, OPEN_PULLS, true);
  if (r.code !== 0) throw new Error(ghError(r));
  const pages = (JSON.parse(r.stdout) as any[]).map(p => {
    if (p.errors?.length) throw new Error("GitHub didn't finish listing open pull requests.");
    return p.data.repository.pullRequests;
  });
  if (pages.at(-1)?.pageInfo?.hasNextPage !== false) throw new Error("GitHub didn't finish listing open pull requests.");
  return pages.flatMap(p => p.nodes).filter(p => p?.state === "OPEN");
}

async function pullRows(repo: string, sh: Runner, ids: number[]) {
  const selection = ids.map(n => `p${n}: pullRequest(number: ${n}) { ${PR_FIELDS} }`).join("\n");
  const r = await graphql(sh, repo, `query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { ${selection} } }`);
  let raw;
  try { raw = JSON.parse(r.stdout); } catch { throw new Error(ghError(r)); }
  const rows = raw?.data?.repository;
  const errors = raw?.errors ?? [];
  if (!rows || errors.some((e: any) => e.path?.[0] !== "repository" || !e.path?.[1])) throw new Error(ghError(r));
  return ids.map(n => {
    const key = `p${n}`;
    const row = rows[key];
    const failed = errors.filter((e: any) => e.path?.[1] === key);
    if (failed.some((e: any) => !row || e.path?.[2] !== "statusCheckRollup") || !(key in rows)) {
      return { error: failed[0]?.message || ghError(r) };
    }
    if (!row || row.state === "MERGED" || row.state === "CLOSED") return null;
    if (row.state !== "OPEN" || row.number !== n) return { error: "GitHub returned an incomplete pull request." };
    const contexts = row.statusCheckRollup?.contexts;
    const checks = (contexts?.nodes ?? []).filter(Boolean);
    const incomplete = failed.length > 0 || !Object.hasOwn(row, "statusCheckRollup") ||
      (row.statusCheckRollup != null && contexts?.totalCount !== checks.length);
    return { ...row, ...(incomplete ? { checksError: NO_CHECKS } : {}), statusCheckRollup: checks
      .map((c: any) => ({ ...c, workflowName: c.checkSuite?.workflowRun?.workflow?.name })) };
  });
}

function pullRow(hub: Hub, key: string, repo: string, sh: Runner, n: number) {
  if (!Number.isSafeInteger(n) || n <= 0 || n > 2_147_483_647) throw new Error("Invalid pull request number.");
  return cached(hub, `${key}:${n}`, () => new Promise<any>(resolve => {
    let groups = pending.get(hub);
    if (!groups) pending.set(hub, groups = new Map());
    let group = groups.get(key);
    if (!group) {
      const batch = new Map<number, (row: any) => void>();
      groups.set(key, group = batch);
      setTimeout(() => {
        groups.delete(key);
        const ids = [...batch.keys()];
        for (let i = 0; i < ids.length; i += PR_BATCH) {
          const chunk = ids.slice(i, i + PR_BATCH);
          pullRows(repo, sh, chunk).then(rows => chunk.forEach((id, j) => batch.get(id)!(rows[j])),
            e => chunk.forEach(id => batch.get(id)!({ error: (e as Error).message })));
        }
      }, 10); // coalesce requests arriving from different tabs in the same burst
    }
    group.set(n, resolve);
  }));
}

const MAX_FILES = 5000, MAX_TEXT = 400_000;
const STATUS: Record<string, DiffFile["status"]> = { A: "added", M: "modified", D: "deleted", U: "modified" };

/** A path inside the worktree: relative, no way out of it. */
function inside(path: unknown) {
  const p = String(path ?? "");
  if (!p || p.length > 4096 || p.startsWith("/") || p.split("/").some((x) => x === ".." || x === "") || p.includes("\0")) throw new Error("Not a file of this task.");
  return p;
}

export async function worktree(hub: Hub, w: Where, what: string, path?: string): Promise<unknown> {
  const sh = (argv: string[], cwd = w.folder) => hub.call<{ code: number; stdout: string; stderr: string }>("machine.exec", { argv, cwd, ...(w.machine ? { on: w.machine } : {}), timeout: 60 }, 70_000)
    .then((r) => ({ code: r.code, stdout: Buffer.from(r.stdout ?? "", "base64").toString("utf8"), stderr: Buffer.from(r.stderr ?? "", "base64").toString("utf8") }));
  const git = (args: string[]) => sh(["git", ...READ, ...args]);

  if (what === "pr") {
    if (!w.pr?.number && !w.branch) return { why: VIEW_WORDS.noBranch };
    const noOpen = { why: "This task has no open pull request." };
    if (w.prEnded || w.pr?.closed) return noOpen;
    try {
      let repo = w.pr?.repo;
      if (!repo) {
        const r = await sh(["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"]);
        if (r.code !== 0 || !r.stdout.trim()) return noOpen;
        repo = r.stdout.trim();
      }
      if (!/^[\w.-]+\/[\w.-]+$/.test(repo)) throw new Error("GitHub repository should be owner/name.");
      const key = JSON.stringify([w.machine, repo.toLowerCase()]);
      let number = w.pr?.number;
      if (!number) {
        const rows = await cached(hub, `${key}:open`, () => openPulls(repo, sh));
        number = rows.find(p => !p.isCrossRepository && p.headRefName === w.branch && (!w.base || p.baseRefName === w.base))?.number;
      }
      if (!number) return noOpen;
      const row = await pullRow(hub, key, repo, sh, number);
      if (!row) return noOpen;
      if (row.error) return { error: row.error };
      if (!w.pr?.number && (row.isCrossRepository || row.headRefName !== w.branch || (w.base && row.baseRefName !== w.base))) return noOpen;
      const p = prOf(row);
      const pr: PullRequest = { number: p.number, title: p.title, state: p.state, url: p.url, head: p.head, base: p.base, add: p.add, del: p.del, files: p.files,
        ...(row.checksError ? { checksError: row.checksError } : {}),
        checks: p.checks.map((c: any) => ({ name: c.name, state: c.state, ...(c.url ? { url: c.url } : {}), ...(c.workflow ? { workflow: c.workflow } : {}) })) };
      return { pr };
    } catch (e) { return { error: (e as Error).message }; }
  }
  if (what === "dir") {
    // one folder of the task's (the window's Files lists them one at a time, as you open them)
    const p = path ? inside(path) : "";
    const r = await sh(["sh", "-c", LIST_DIR, "files", p ? `${w.folder}/${p}` : w.folder], "/").catch(() => null);
    if (!r || r.code !== 0) return { error: VIEW_WORDS.folderGone };
    const all = dirEntries(r.stdout);
    // where it is, as the window's bar says it: home as ~, another machine's as machine:folder
    const root = w.machine ? `${w.machine}:${w.folder}` : w.folder === HOME ? "~" : w.folder.startsWith(HOME + "/") ? `~${w.folder.slice(HOME.length)}` : w.folder;
    return { root, entries: all.slice(0, PER_FOLDER), ...(all.length > PER_FOLDER ? { limited: true } : {}) };
  }
  if (what === "marks") {
    // the letter beside each changed file in Files, by its path inside the task's folder
    const top = await sh(["git", "rev-parse", "--show-prefix"]).catch(() => null);
    if (!top || top.code !== 0) return { marks: {} };
    const prefix = top.stdout.trim();
    const st = await sh(["git", ...MARK_ARGS]);
    const marks: Record<string, string> = {};
    if (st.code === 0) for (const e of st.stdout.split("\0").filter(Boolean).slice(0, 5000)) {
      const p = e.slice(3);
      if (p.startsWith(prefix)) marks[p.slice(prefix.length)] = markOf(e.slice(0, 2));
    }
    return { marks };
  }
  if (what === "files") {
    const r = await git(["ls-files", "--cached", "--others", "--exclude-standard", "-z"]);
    if (r.code !== 0) return { error: "This task's folder can't be read." };
    const all = r.stdout.split("\0").filter(Boolean).sort();
    const out: TreeFiles = { files: all.slice(0, MAX_FILES), ...(all.length > MAX_FILES ? { more: true } : {}) };
    return out;
  }
  if (what === "file") {
    const p = inside(path);
    const r = await sh(["sh", "-c", 'f="$1"; [ -f "$f" ] || exit 3; wc -c < "$f"; head -c "$2" "$f"', "file", p, String(MAX_TEXT)]).catch(() => null);
    if (!r || r.code !== 0) return { error: VIEW_WORDS.fileGone };
    const nl = r.stdout.indexOf("\n");
    const size = Number(r.stdout.slice(0, nl).trim()) || 0, text = r.stdout.slice(nl + 1);
    const out: FileText = text.includes("\0") ? { path: p, size, binary: true } : { path: p, size, text, ...(size > MAX_TEXT ? { tooBig: true } : {}) };
    return out;
  }
  // as the window's Changes: not a git folder, or gone (a finished task's worktree is removed), said plainly
  const top = await sh(["git", "rev-parse", "--show-toplevel"]).catch(() => null);
  if (top?.code !== 0) return { error: top && (await sh(["test", "-d", w.folder]).catch(() => null))?.code === 0 ? VIEW_WORDS.notGit : VIEW_WORDS.folderGone };
  const vs = await against(git, { base: w.base ?? null, start: w.start ?? null });
  if (!vs) return { error: VIEW_WORDS.noCommits };
  if (what === "diff") {
    const [names, nums, fresh] = await Promise.all([
      git(["diff", vs.rev, "--name-status", "-z", "--no-renames"]),
      git(["diff", vs.rev, "--numstat", "-z", "--no-renames"]),
      git(["ls-files", "--others", "--exclude-standard", "-z"]),
    ]);
    if ([names, nums, fresh].some((r) => r.code !== 0)) return { error: "This task's changes can't be read." };
    const files: DiffFile[] = changedFiles(names.stdout, nums.stdout, fresh.stdout).slice(0, 1000)
      .map((f: any) => ({ path: f.path, status: STATUS[f.status] ?? "modified", add: f.add, del: f.del, ...(f.binary ? { binary: true } : {}) }));
    const out: Diff = { base: vs.label ?? "its last commit", against: vs.label ?? null, files, add: files.reduce((n, f) => n + f.add, 0), del: files.reduce((n, f) => n + f.del, 0) };
    return out;
  }
  if (what === "patch") {
    const p = inside(path);
    let r = await git(["diff", vs.rev, "--no-ext-diff", "--no-textconv", "--no-color", "--", p]);
    // a file new to git: all of it is added
    if (r.code === 0 && !r.stdout) r = await git(["diff", "--no-index", "--no-color", "--", "/dev/null", p]);
    const text = r.stdout;
    const out: Patch = { path: p, text: text.slice(0, MAX_TEXT), ...(text.length > MAX_TEXT ? { tooBig: true } : {}), ...(/^Binary files/m.test(text) ? { binary: true } : {}) };
    return out;
  }
  throw new Error("Ask for dir, marks, files, file, diff, patch or pr.");
}
