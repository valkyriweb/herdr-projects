import { expect, test } from "bun:test";
import type { Hub } from "./hub.ts";
import { worktree } from "./worktree.ts";

const page = (...nodes: any[]) => ({ data: { repository: { pullRequests: { nodes } } } });
const pr = (number: number, state = "OPEN") => ({ number, state, title: "Change " + number,
  headRefName: "work-" + number, baseRefName: "main", statusCheckRollup: { contexts: { nodes: [
    { __typename: "StatusContext", context: "lint", state: "SUCCESS", targetUrl: "https://example.com/check" },
  ] } } });
const output = (data: unknown) => Buffer.from(JSON.stringify(data)).toString("base64");

test("worktrees of one repository share a paginated open-PR query and skip terminal PRs", async () => {
  const calls: { argv: string[]; on?: string }[] = [];
  const hub = { call: async (_: string, p: { argv: string[]; on?: string }) => {
    calls.push(p);
    if (p.argv[1] === "repo") return { code: 0, stdout: Buffer.from("o/r\n").toString("base64") };
    return { code: 0, stdout: output([page(pr(1), pr(2, "MERGED")), page(pr(3), pr(4, "CLOSED"))]) };
  } } as unknown as Hub;
  const where = { folder: "/work/one", machine: null, pr: { number: 1, repo: "o/r" } };
  const [first, later, missing, closed, merged, byBranch] = await Promise.all([
    worktree(hub, where, "pr"),
    worktree(hub, { ...where, folder: "/work/three", pr: { ...where.pr, number: 3 } }, "pr"),
    worktree(hub, { ...where, pr: { ...where.pr, number: 4 } }, "pr"),
    worktree(hub, { ...where, pr: { ...where.pr, number: 4, closed: true } }, "pr"),
    worktree(hub, { ...where, prEnded: true }, "pr"),
    worktree(hub, { ...where, pr: null, branch: "work-3", base: "main" }, "pr"),
  ]);
  expect(first).toMatchObject({ pr: { number: 1, checks: [{ name: "lint", state: "pass", url: "https://example.com/check" }] } });
  expect(later).toMatchObject({ pr: { number: 3 } });
  expect(byBranch).toEqual(later);
  for (const r of [missing, closed, merged]) expect(r).toEqual({ why: "This task has no open pull request." });
  const queries = () => calls.filter(x => x.argv[1] === "api");
  expect(queries()).toHaveLength(1);
  expect(queries()[0].argv.slice(0, 5)).toEqual(["gh", "api", "graphql", "--paginate", "--slurp"]);
  expect(queries()[0].argv.at(-1)).toContain("states: [OPEN]");
  await worktree(hub, { ...where, machine: "other" }, "pr");
  expect(queries().map(x => x.on)).toEqual([undefined, "other"]);
});

test("a failed batch is shared and not replaced by per-PR requests", async () => {
  let calls = 0;
  const hub = { call: async () => { calls++; return { code: 1, stderr: Buffer.from("GitHub unreachable").toString("base64") }; } } as unknown as Hub;
  const where = { folder: "/work", machine: null, pr: { repo: "o/r", number: 1 } };
  const got = await Promise.all([worktree(hub, where, "pr"), worktree(hub, { ...where, pr: { ...where.pr, number: 2 } }, "pr")]);
  expect(got).toEqual([{ error: "GitHub unreachable" }, { error: "GitHub unreachable" }]);
  expect(calls).toBe(1);
});
