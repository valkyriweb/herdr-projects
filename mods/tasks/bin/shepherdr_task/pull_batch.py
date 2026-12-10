"""Repository-sized pull request reads for the scheduler. Explicit actions still verify their own PR."""
import json

from .github import gh, latest_checks


# Only branch discovery needs an open-PR listing. The expensive fields are read only for tracked PRs.
OPEN = """query($owner: String!, $name: String!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: [OPEN], first: 100, after: $endCursor) {
      pageInfo { endCursor hasNextPage }
      nodes { number state url headRefName baseRefName isCrossRepository }
    }
  }
}"""
LIFECYCLE = "state mergedAt closedAt headRefOid mergeCommit { oid }"
VIEW = LIFECYCLE + " mergeable reviewDecision mergeStateStatus"
CHECKS = """headRefOid
  statusCheckRollup { contexts(first: 100) { totalCount nodes {
    __typename
    ... on StatusContext { context state targetUrl }
    ... on CheckRun { name status conclusion detailsUrl startedAt completedAt
      checkSuite { workflowRun { workflow { name } } }
    }
  } } }
  commits(last: 1) { nodes { commit { oid checkSuites(first: 100) {
    totalCount nodes { status workflowRun { id } }
  } } } }"""
# At most 20 * (100 contexts + 100 suites), rather than multiplying by all open PRs.
BATCH = 20


def query(repo, text, *, pages=False):
    owner, sep, name = repo.partition("/")
    if not sep or not owner or not name:
        return None
    flags = ("--paginate", "--slurp") if pages else ()
    ok, out, _ = gh("api", "graphql", *flags, "-f", f"owner={owner}", "-f", f"name={name}", "-f", f"query={text}")
    try:
        raw = json.loads(out)
        if not pages:
            # gh exits nonzero for GraphQL partial errors but still prints the valid siblings.
            return raw
        if ok and raw and not any(p.get("errors") for p in raw):
            return [p["data"]["repository"] for p in raw]
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def open_pulls(repo):
    pages = query(repo, OPEN, pages=True)
    if not pages:
        return None
    try:
        if pages[-1]["pullRequests"]["pageInfo"]["hasNextPage"] is not False:
            return None
        return {p["number"]: p for page in pages for p in page["pullRequests"]["nodes"] if p["state"] == "OPEN"}
    except (KeyError, TypeError, AttributeError):
        return None


def by_number(repo, numbers, fields):
    ids = sorted({n for n in numbers if type(n) is int and 0 < n <= 2_147_483_647})
    found = {}
    for i in range(0, len(ids), BATCH):
        chunk = ids[i:i + BATCH]
        aliases = "\n".join(f"p{n}: pullRequest(number: {n}) {{ {fields} }}" for n in chunk)
        raw = query(repo, "query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { "
                    + aliases + " } }")
        try:
            rows = raw["data"]["repository"]
            # A pathless error or a repository-level error cannot be assigned to just one PR.
            paths = [e.get("path") or [] for e in (raw.get("errors") or [])]
            if any(len(p) < 2 or p[0] != "repository" for p in paths):
                continue
            failed = {p[1] for p in paths}
            for n in chunk:
                key = f"p{n}"
                if key not in failed and isinstance(row := rows.get(key), dict):
                    found[n] = row
        except (KeyError, TypeError, AttributeError):
            continue
    return found


def lifecycle(repo, numbers):
    """Only state and closure evidence; never infer closure from an empty result."""
    return by_number(repo, numbers, LIFECYCLE)


def views(repo, numbers):
    rows = {n: p for n, p in by_number(repo, numbers, VIEW).items() if p.get("state") in ("OPEN", "MERGED", "CLOSED")}
    checks = by_number(repo, (n for n, row in rows.items() if row.get("state") == "OPEN"), CHECKS)
    for n, row in rows.items():
        if row.get("state") != "OPEN":
            continue
        try:
            c = checks[n]
            head = row["headRefOid"]
            rollup = c["statusCheckRollup"]
            contexts = rollup["contexts"] if rollup else {"totalCount": 0, "nodes": []}
            commit, = c["commits"]["nodes"]
            suites = commit["commit"]["checkSuites"]
            nodes = suites["nodes"]
            if (not head or head != c["headRefOid"] or head != commit["commit"]["oid"]
                    or contexts["totalCount"] != len(contexts["nodes"]) or any(x is None for x in contexts["nodes"])
                    or suites["totalCount"] != len(nodes) or any(x is None for x in nodes)):
                raise ValueError("incomplete checks or changed PR head")
            row["statusCheckRollup"] = latest_checks([
                dict(x, workflowName=(((x.get("checkSuite") or {}).get("workflowRun") or {}).get("workflow") or {}).get("name"))
                for x in contexts["nodes"]
            ])
            row["runs_pending"] = any(x.get("workflowRun") and x["status"] != "COMPLETED" for x in nodes)
        except (KeyError, TypeError, ValueError, AttributeError):
            # Keep state and merge/closure readable without the checks permissions. Unknown is never green.
            row["checks_unknown"] = True
    return rows
