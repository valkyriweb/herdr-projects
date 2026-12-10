"""Repository-sized pull request reads for the scheduler. Explicit actions still verify their own PR."""
import json

from .github import check_rows, gh, latest_checks, pr_pending, runs_pending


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


def permission_error(error):
    message = str(error.get("message") or "").lower()
    return "rate limit" not in message and (error.get("type") in ("FORBIDDEN", "INSUFFICIENT_SCOPES")
            or "resource not accessible" in message or "insufficient scope" in message)


def by_number(repo, numbers, fields, denied_ids=None):
    ids = sorted({n for n in numbers if type(n) is int and 0 < n <= 2_147_483_647})
    found = {}
    for i in range(0, len(ids), BATCH):
        chunk = ids[i:i + BATCH]
        aliases = "\n".join(f"p{n}: pullRequest(number: {n}) {{ {fields} }}" for n in chunk)
        raw = query(repo, "query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { "
                    + aliases + " } }")
        try:
            errors = [(e.get("path") or [], e) for e in (raw.get("errors") or [])]
            # A pathless or repository-level error cannot be assigned to just one PR.
            if any(len(p) < 2 or p[0] != "repository" for p, _ in errors):
                if denied_ids is not None and all(permission_error(e) for _, e in errors):
                    denied_ids.update(chunk)
                continue
            rows = (raw.get("data") or {}).get("repository") or {}
            for n in chunk:
                key = f"p{n}"
                failed = [(p, e) for p, e in errors if p[1] == key]
                if not failed and isinstance(row := rows.get(key), dict):
                    found[n] = row
                elif failed and denied_ids is not None and all(permission_error(e) for _, e in failed):
                    denied_ids.add(n)
        except (KeyError, TypeError, AttributeError):
            continue
    return found


def lifecycle(repo, numbers):
    """Only state and closure evidence; never infer closure from an empty result."""
    return by_number(repo, numbers, LIFECYCLE)


def views(repo, numbers):
    rows = {n: p for n, p in by_number(repo, numbers, VIEW).items() if p.get("state") in ("OPEN", "MERGED", "CLOSED")}
    denied_ids = set()
    checks = by_number(repo, (n for n, row in rows.items() if row["state"] == "OPEN"), CHECKS, denied_ids)
    for n, row in rows.items():
        if row["state"] != "OPEN":
            continue
        head = row.get("headRefOid")
        if n in denied_ids and head:
            # SHEP-179: some tokens cannot read GraphQL's checks, but can still read them over REST.
            rest, whole = check_rows(repo, head)
            row["statusCheckRollup"] = latest_checks(rest)
            if not whole:
                row["checks_unknown"] = True
            if whole and not pr_pending(row) and runs_pending(repo, head):
                row["runs_pending"] = True
            continue
        try:
            c = checks[n]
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
            # Transport errors, truncation and moving heads are not permissions errors or green checks.
            row.update(checks_incomplete=True, runs_pending=True)
    return rows
