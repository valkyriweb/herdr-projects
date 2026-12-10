"""The scheduler's repository-sized pull request reads. Explicit actions still verify their own PR."""
import json

from .github import gh, latest_checks


OPEN = """query($owner: String!, $name: String!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: [OPEN], first: 100, after: $endCursor) {
      pageInfo { endCursor hasNextPage }
      nodes { number state url headRefName baseRefName headRefOid isCrossRepository
        mergeable reviewDecision mergeStateStatus
        statusCheckRollup { contexts(first: 100) { totalCount nodes {
          __typename
          ... on StatusContext { context state targetUrl }
          ... on CheckRun { name status conclusion detailsUrl startedAt completedAt
            checkSuite { workflowRun { workflow { name } } }
          }
        } } }
        commits(last: 1) { nodes { commit { oid checkSuites(first: 100) { totalCount nodes { status workflowRun { id } } } } } }
      }
    }
  }
}"""


def query(repo, text, *, pages=False):
    owner, sep, name = repo.partition("/")
    if not sep or not owner or not name:
        return None
    flags = ("--paginate", "--slurp") if pages else ()
    ok, out, _ = gh("api", "graphql", *flags, "-f", f"owner={owner}", "-f", f"name={name}", "-f", f"query={text}")
    if not ok:
        return None
    try:
        raw = json.loads(out)
        data = [p["data"]["repository"] for p in (raw if pages else [raw]) if not p.get("errors")]
        return data if data and all(isinstance(p, dict) for p in data) and (not pages or len(data) == len(raw)) else None
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def open_pulls(repo):
    pages = query(repo, OPEN, pages=True)
    if not pages:
        return None
    try:
        if pages[-1]["pullRequests"]["pageInfo"]["hasNextPage"] is not False:
            return None
        rows = {}
        for page in pages:
            for p in page["pullRequests"]["nodes"]:
                if p["state"] != "OPEN":
                    continue
                rollup = p.pop("statusCheckRollup", None)
                contexts = rollup["contexts"] if rollup else {"totalCount": 0, "nodes": []}
                checks = [dict(c, workflowName=((((c.get("checkSuite") or {}).get("workflowRun") or {})
                                                 .get("workflow") or {}).get("name"))) for c in contexts["nodes"] if c]
                p["statusCheckRollup"] = latest_checks(checks)
                commits = p.pop("commits")["nodes"]
                commit = commits[0]["commit"] if commits else {}
                suites = commit.get("checkSuites") or {}
                nodes = suites.get("nodes") or []
                if (commit.get("oid") != p["headRefOid"] or suites.get("totalCount") != len(nodes)
                        or contexts["totalCount"] != len(checks) or any(not n for n in nodes)):
                    p["checks_unknown"] = True
                    p["runs_pending"] = True  # incomplete data doesn't green-light a scheduled merge
                elif any(n.get("workflowRun") and n["status"] != "COMPLETED" for n in nodes):
                    p["runs_pending"] = True
                rows[p["number"]] = p
        return rows
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def lifecycle(repo, numbers):
    """Only state and closure evidence for absent or retiring PRs; never infer closure from an empty list."""
    ids = sorted({n for n in numbers if type(n) is int and n > 0})
    if not ids:
        return {}
    aliases = "\n".join(f"p{n}: pullRequest(number: {n}) {{ state mergedAt closedAt headRefOid mergeCommit {{ oid }} }}" for n in ids)
    pages = query(repo, "query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { "
                  + aliases + " } }")
    return {n: pages[0].get(f"p{n}") for n in ids} if pages else {}
