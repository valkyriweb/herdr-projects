import { expect, test } from "bun:test";
import type { Hub } from "./hub.ts";
import { worktree } from "./worktree.ts";

const page = (hasNextPage: boolean, ...nodes: any[]) => ({ data: { repository: { pullRequests: { pageInfo: { hasNextPage }, nodes } } } });
const pr = (number: number, state = "OPEN") => ({ number, state, title: "Change " + number,
  headRefName: "work-" + number, baseRefName: "main", statusCheckRollup: { contexts: { totalCount: 1, nodes: [
    { __typename: "StatusContext", context: "lint", state: "SUCCESS", targetUrl: "https://example.com/check" },
  ] } } });
const output = (data: unknown) => Buffer.from(JSON.stringify(data)).toString("base64");
const where = { folder: "/work/one", machine: null, pr: { number: 1, repo: "o/r" } };
const known = (number: number) => ({ ...where, pr: { ...where.pr, number } });

test("only requested PR numbers read checks, coalesced by repository and machine; branch discovery is cheap", async () => {
  const calls: { argv: string[]; cwd: string; on?: string }[] = [];
  const hub = { call: async (_: string, p: { argv: string[]; cwd: string; on?: string }) => {
    calls.push(p);
    if (p.argv[1] === "repo") return { code: 0, stdout: Buffer.from("o/r\n").toString("base64") };
    if (p.argv.includes("--paginate")) return { code: 0, stdout: output([page(true, pr(1)), page(false, pr(3), pr(5))]) };
    return { code: 0, stdout: output({ data: { repository: { p1: pr(1), p3: pr(3), p4: pr(4, "CLOSED") } } }) };
  } } as unknown as Hub;
  const noOpen = { why: "This task has no open pull request." };
  const [first, later, remoteClosed, closed, merged] = await Promise.all([
    worktree(hub, where, "pr"),
    worktree(hub, { ...known(3), folder: "/work/three" }, "pr"),
    worktree(hub, known(4), "pr"),
    worktree(hub, { ...where, pr: { ...where.pr, number: 6, closed: true } }, "pr"),
    worktree(hub, { ...where, prEnded: true }, "pr"),
  ]);
  expect(first).toMatchObject({ pr: { number: 1, checks: [{ name: "lint", state: "pass", url: "https://example.com/check" }] } });
  expect(later).toMatchObject({ pr: { number: 3 } });
  const queries = () => calls.filter(x => x.argv[1] === "api");
  expect(queries()).toHaveLength(1);
  expect(queries()[0].argv.at(-1)).not.toContain("pullRequests(");
  expect(queries()[0].argv.at(-1)).not.toContain("p6:");
  for (const r of [remoteClosed, closed, merged]) expect(r).toEqual(noOpen);
  expect(await worktree(hub, { ...where, pr: null, branch: "work-3", base: "main" }, "pr")).toEqual(later);
  expect(queries()).toHaveLength(2); // branch listing reuses cached PR 3 detail
  expect(queries()[1].argv.slice(0, 5)).toEqual(["gh", "api", "graphql", "--paginate", "--slurp"]);
  expect(queries()[1].argv.at(-1)).not.toContain("statusCheckRollup");
  await worktree(hub, { ...where, machine: "other" }, "pr");
  expect(queries().map(x => x.on)).toEqual([undefined, undefined, "other"]);
  expect(queries().map(x => x.cwd)).toEqual(["/", "/", "/"]);
});

test("a failed batch is shared and not replaced by per-PR requests", async () => {
  let calls = 0;
  const hub = { call: async () => { calls++; return { code: 1, stderr: Buffer.from("GitHub unreachable").toString("base64") }; } } as unknown as Hub;
  const got = await Promise.all([worktree(hub, where, "pr"), worktree(hub, known(2), "pr")]);
  expect(got).toEqual([{ error: "GitHub unreachable" }, { error: "GitHub unreachable" }]);
  expect(calls).toBe(1);
});

test("an unreadable PR does not hide its siblings and incomplete checks aren't presented as complete", async () => {
  const incomplete = pr(2);
  incomplete.statusCheckRollup.contexts.totalCount = 101;
  const hub = { call: async () => ({ code: 1, stdout: output({ data: { repository: { p1: pr(1), p2: incomplete, p3: null } },
    errors: [{ type: "NOT_FOUND", path: ["repository", "p3"], message: "Cannot find PR" }] }) }) } as unknown as Hub;
  const [complete, partial, missing] = await Promise.all([1, 2, 3].map(n => worktree(hub, known(n), "pr")));
  expect((complete as any).pr.checksError).toBeUndefined();
  expect(partial).toMatchObject({ pr: { number: 2, checksError: "GitHub's checks could not all be read." } });
  expect(missing).toEqual({ error: "Cannot find PR" });
});
