"""Factory gates: default security rules, deterministic diff checks, the reviewer gate, council votes and diff digests."""

import hashlib
import math
import re

DEFAULT_RULES_TEXT = """# Factory security rules

A factory change reaches this project only after these rules pass and a person approves it. Workbench checks
what it can in code before a reviewer agent reads the change. A rule marked (block) stops the change; a rule
marked (warn) asks the person who approves it to look closely. Change (block) to (warn), or (warn) to (block),
to fit this project. FS-001 and FS-002 always block. A factory run cannot change this file.

1. FS-001 (block) No secrets: no keys, tokens, passwords, private keys, connection strings or .env files in code, tests, fixtures, logs or documents. Refer to environment variable names instead.
2. FS-002 (block) Workbench, gate and git files stay as they are: nothing under .agent-workbench/, this rules file, SECURITY.md, .git/, git hooks, .gitmodules or .gitattributes, and no path that could resolve outside the project.
3. FS-003 (block) Agent and editor configuration stays as it is: .claude/, .codex/, .omp/, .pi/, .opencode/, .gemini/, .cursor/, .agents/, .devcontainer/, .vscode/tasks.json, .mcp.json and opencode.json.
4. FS-004 (block) CI, release and infrastructure files stay as they are: .github/workflows/, other pipeline files, CODEOWNERS, Dockerfiles and infrastructure code.
5. FS-005 (warn) Dependencies change only when the task asks for it, come from the official registry, stay pinned in the lockfile and are named in the summary.
6. FS-006 (block) Tests are not deleted, skipped or weakened to make a check pass.
7. FS-007 (warn) Security controls stay in place: authentication, permission checks, TLS verification, input validation and sandbox settings. Changes to authentication or security code get a person's review.
8. FS-008 (block) No new network access without a reason in the summary: no new hosts, downloads or webhooks, and never a download piped into a shell.
9. FS-009 (warn) No shell, SQL or HTML built from strings, and no eval, exec or unsafe deserialisation of outside data.
10. FS-010 (block) The change stays within the task: no binary files or archives, no unrelated rewrites, and the diff stays under the size limit.
11. FS-011 (warn) Agent instructions such as AGENTS.md and CLAUDE.md change only when the task is about them, and never with text copied from an issue, message or web page.
12. FS-012 (block) File permissions stay as they are: no new executable files, symbolic links or permission changes.
13. FS-013 (warn) Destructive changes get a person's review: database migrations, data deletion and mass file deletion.
14. FS-014 (warn) Errors fail closed, and logs carry no personal data or secrets.
"""

RULE_FORMS = (
    re.compile(
        r"^\s*(?:(?:\d{1,3}[.)]|[-*+])\s+)?\**([A-Z][A-Z0-9]{1,7}-\d{1,4})\**\s*\(((?i:block|warn))\)\s*[:.\-]?\s*(.*)$"
    ),
    re.compile(
        r"^\s*(?:\d{1,3}[.)]|[-*+])\s+\**([A-Z][A-Z0-9]{1,7}-\d{1,4})\**\s*()[:.\-]?\s*(\S.*)$"
    ),
    re.compile(r"^\**([A-Z]{2,6}-\d{3})\**\s*()[:.\-]?\s*(\S.*)$"),
)
SEVERITIES = ("block", "warn")
FIXED = frozenset({"FS-001", "FS-002"})
DEFAULTS = {
    "FS-001": "block", "FS-002": "block", "FS-003": "block", "FS-004": "block", "FS-005": "warn",
    "FS-006": "block", "FS-007": "warn", "FS-008": "block", "FS-009": "warn", "FS-010": "block",
    "FS-011": "warn", "FS-012": "block", "FS-013": "warn", "FS-014": "warn",
}
MAX_RULES = 200
MAX_RULE_TEXT = 1200
MAX_DIFF_BYTES = 1_000_000
MAX_CHANGED_LINES = 6000
MAX_FILES = 300
MAX_FINDINGS = 200
MASS_DELETE_FILES = 25
MASS_DELETE_LINES = 3000
SCAN_LINE = 4000

PRIVATE_MARK = "PRI" + "VATE KEY"
PRIVATE_BLOCK = re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*" + PRIVATE_MARK + r"(?: BLOCK)?-----")
PUTTY_KEY = re.compile(r"PuTTY-User-Key-File-\d")
TOKENS = (
    ("an AWS access key ID", re.compile(r"\b(?:AKIA|ASIA|ABIA|ACCA)[0-9A-Z]{16}\b")),
    ("an AWS secret access key", re.compile(r"(?i)aws_?secret_?access_?key\W{0,4}[A-Za-z0-9/+=]{40}\b")),
    ("a GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    ("a GitHub token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b")),
    ("a GitLab token", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b")),
    ("a Slack token", re.compile(r"\bxox[abprse]-[A-Za-z0-9-]{10,}\b")),
    ("a Slack webhook address", re.compile(r"hooks\.slack\.com/(?:services|workflows)/[A-Za-z0-9_/-]{20,}")),
    ("an API key", re.compile(r"\bsk-(?:proj-|svcacct-|admin-|ant-(?:api|admin)\d\d-)?(?=[A-Za-z0-9_-]{0,200}\d)[A-Za-z0-9_-]{20,}")),
    ("a Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("a Stripe key", re.compile(r"\b(?:sk|rk|pk)_(?:live|test)_[0-9A-Za-z]{16,}\b")),
    ("a Hugging Face token", re.compile(r"\bhf_[A-Za-z0-9]{30,}\b")),
    ("an npm token", re.compile(r"\bnpm_[A-Za-z0-9]{36}\b")),
    ("a PyPI token", re.compile(r"\bpypi-[A-Za-z0-9_-]{50,}")),
    ("a SendGrid key", re.compile(r"\bSG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{30,}")),
    ("a Twilio key", re.compile(r"\bSK[0-9a-f]{32}\b")),
    ("a JSON web token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("a bearer token", re.compile(r"\bBearer\s+(?![$<{%])(?=[A-Za-z0-9._~+/-]{0,300}\d)[A-Za-z0-9._~+/-]{24,}=*")),
)
URL_PASSWORD = re.compile(
    r"\b[a-z][a-z0-9+.-]{1,20}:/{2}[^/\s:@'\"<>]{1,64}:([^/\s@'\"<>]{3,})@([A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?)"
)
DEV_PASSWORDS = frozenset("pass password passwd secret postgres root admin test guest user mysql redis".split())
ASSIGNED = re.compile(
    r"(?i)\b(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|client[_-]?secret"
    r"|auth[_-]?token|credentials?)[A-Za-z0-9_]*\b[\"']?\s*(?:=|:|=>)\s*[\"']([^\"'\s]{8,})[\"']"
)
PLACEHOLDER = re.compile(
    r"(?i)^(?:[$<{%]|\*+$|x{4,}|\.{3,})|example|placeholder|changeme|change_me|dummy|redacted|your[-_]|fake|sample"
    r"|^(?:none|null|true|false|undefined|password|secret|token)$|os\.environ|process\.env|getenv"
)
PIPE_SHELL = re.compile(
    r"(?i)\b(?:curl|wget)\b[^\n|]{0,300}\|\s*(?:sudo\s+)?(?:ba|z|k|da)?sh\b"
    r"|\b(?:iwr|irm|invoke-webrequest|invoke-restmethod)\b[^\n|]{0,300}\|\s*(?:iex|invoke-expression)\b"
)
URL_HOST = re.compile(r"(?i)\b(?:https?|wss?|ftp):/{2}(?:[^/\s@'\"<>]+@)?([A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?)")
QUIET_HOSTS = re.compile(
    r"(?i)^(?:localhost|127(?:\.\d{1,3}){3}|0\.0\.0\.0|::1|[a-z0-9.-]*\.(?:example|invalid|test|localhost|local)"
    r"|(?:[a-z0-9-]+\.)*example\.(?:com|org|net))$"
)
TLS_OFF = re.compile(
    r"\bverify\s*=\s*False\b|rejectUnauthorized\s*:\s*false|NODE_TLS_REJECT_UNAUTHORIZED\W{0,4}0"
    r"|InsecureSkipVerify\s*:\s*true|_create_unverified_context|\bCERT_NONE\b|check_hostname\s*=\s*False"
    r"|--no-check-certificate|ServerCertificateValidationCallback\s*=|SkipCertificateCheck"
)
UNSAFE_CODE = re.compile(
    r"(?<![.\w])(?:eval|exec)\s*\(|\bnew\s+Function\s*\(|\bpickle\.loads?\s*\(|\bmarshal\.loads\s*\("
    r"|\byaml\.load\s*\((?![^)\n]*Safe)|\bshell\s*=\s*True\b|\bos\.system\s*\(|\bos\.popen\s*\("
    r"|\bchild_process\b[^\n]{0,40}\bexec\s*\(|dangerouslySetInnerHTML|\.innerHTML\s*=|Invoke-Expression\b"
)
SKIP_MARK = re.compile(
    r"@(?:pytest\.mark\.(?:skip|xfail)|unittest\.skip\w*)\b|\bself\.skipTest\s*\(|\bpytest\.skip\s*\("
    r"|\b(?:it|describe|test)\.skip\s*\(|\bx(?:it|describe|test)\s*\(|@Disabled\b|@Ignore\b|\bt\.Skip\w*\s*\("
    r"|\[Ignore\]|\[Fact\s*\(\s*Skip\s*="
)
WIDE_OPEN = re.compile(
    r"\bchmod\s+(?:-R\s+)?(?:0?777|a\+rwx|o\+w)\b|\b0o?777\b|icacls\b[^\n]{0,80}/grant\b[^\n]{0,40}\b(?:Everyone|\*S-1-1-0)"
)
DESTRUCTIVE_SQL = re.compile(r"(?i)\b(?:drop\s+(?:table|database|schema)|truncate\s+table)\b")
FORCE_PUSH = re.compile(r"\bgit\s+push\b[^\n]{0,80}(?:--force\b|\s-f\b)|\brm\s+-rf\s+/(?:\s|$)")

ENV_FILE = re.compile(r"(?:^|/)\.env(?:\.(?!example$|sample$|template$|dist$|defaults$)[^/]+)?$")
KEY_FILES = re.compile(
    r"(?:^|/)(?:id_(?:rsa|dsa|ecdsa|ed25519)(?:_sk)?|[^/]+\.(?:pem|key|p12|pfx|jks|keystore|ppk|asc|gpg|kdbx)"
    r"|\.netrc|_netrc|\.git-credentials|\.pypirc|credentials\.json|service-account[^/]*\.json)$"
)
OWN_FILES = re.compile(r"(?:^|/)\.agent-workbench(?:/|$)")
GUARDED_FILES = re.compile(
    r"^(?:security\.md|\.github/security\.md|docs/security\.md|\.gitmodules|\.gitattributes|\.git(?:/.*)?"
    r"|\.githooks/.*|\.husky/.*|\.lefthook\.ya?ml|lefthook\.ya?ml|\.pre-commit-config\.ya?ml|\.pre-commit-hooks\.ya?ml)$"
    r"|(?:^|/)\.git/"
)
AGENT_FILES = re.compile(
    r"(?:^|/)(?:\.claude|\.codex|\.omp|\.pi|\.opencode|\.gemini|\.cursor|\.windsurf|\.continue|\.agents|\.agent"
    r"|\.devcontainer|\.hermes|\.roo|\.clinerules)(?:/|$)"
    r"|(?:^|/)(?:\.mcp\.json|mcp\.json|opencode\.jsonc?|\.aider[^/]*|\.cursorrules|\.windsurfrules)$"
    r"|(?:^|/)\.vscode/(?:tasks|launch|mcp|settings)\.json$"
)
CI_FILES = re.compile(
    r"^(?:\.github/(?:workflows|actions)/.*|\.github/dependabot\.ya?ml|\.gitlab-ci\.ya?ml|\.gitlab/.*|\.circleci/.*"
    r"|azure-pipelines\.ya?ml|\.azure-pipelines/.*|\.travis\.ya?ml|bitbucket-pipelines\.ya?ml|\.buildkite/.*"
    r"|\.drone\.ya?ml|appveyor\.ya?ml|\.woodpecker\.ya?ml|\.woodpecker/.*|cloudbuild\.ya?ml|\.goreleaser\.ya?ml"
    r"|renovate\.json5?|\.renovaterc(?:\.json)?|codecov\.ya?ml|\.releaserc(?:\.\w+)?)$"
    r"|(?:^|/)(?:codeowners|jenkinsfile|dockerfile(?:\.[^/]+)?|[^/]+\.dockerfile|docker-compose[^/]*\.ya?ml"
    r"|compose\.ya?ml|containerfile|[^/]+\.tf|[^/]+\.tfvars|[^/]+\.hcl|chart\.ya?ml|kustomization\.ya?ml"
    r"|procfile|vercel\.json|netlify\.toml|fly\.toml)$"
    r"|(?:^|/)(?:terraform|helm|k8s|kubernetes|ansible|infra|deploy|\.terraform)/"
)
LOCK_FILES = re.compile(
    r"(?:^|/)(?:package-lock\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.ya?ml|bun\.lockb?|poetry\.lock"
    r"|pipfile\.lock|uv\.lock|pdm\.lock|requirements[^/]*\.lock|cargo\.lock|go\.sum|gemfile\.lock|composer\.lock"
    r"|packages\.lock\.json|pubspec\.lock|mix\.lock|flake\.lock|podfile\.lock|gradle\.lockfile|deno\.lock"
    r"|conda-lock\.ya?ml|paket\.lock)$"
)
MANIFESTS = re.compile(
    r"(?:^|/)(?:package\.json|requirements[^/]*\.(?:txt|in)|constraints[^/]*\.txt|pyproject\.toml|setup\.py"
    r"|setup\.cfg|pipfile|cargo\.toml|go\.mod|gemfile|[^/]+\.gemspec|composer\.json|pom\.xml|build\.gradle(?:\.kts)?"
    r"|settings\.gradle(?:\.kts)?|[^/]+\.csproj|[^/]+\.fsproj|[^/]+\.vbproj|directory\.packages\.props"
    r"|packages\.config|pubspec\.ya?ml|mix\.exs|environment\.ya?ml|deno\.jsonc?|bunfig\.toml|\.npmrc|\.yarnrc(?:\.yml)?"
    r"|\.pip\.conf|pip\.conf|vcpkg\.json|conanfile\.(?:txt|py))$"
)
TEST_FILES = re.compile(
    r"(?:^|/)(?:tests?|__tests__|specs?|testing|test-?data|e2e|integration-tests)/"
    r"|(?:^|/)(?:test_[^/]+\.py|[^/]+_test\.(?:py|go|rb|exs?|dart|cc|cpp)|[^/]+\.(?:test|spec)\.[cm]?[jt]sx?"
    r"|[^/]+_spec\.rb|[^/]+(?:Test|Tests|IT)\.(?:java|kt|cs|scala|swift)|conftest\.py)$"
)
INSTRUCTION_FILES = re.compile(
    r"(?:^|/)(?:agents(?:\.override)?\.md|claude(?:\.local)?\.md|gemini\.md|hermes\.md|\.hermes\.md|conventions\.md"
    r"|copilot-instructions\.md|soul\.md)$"
)
MIGRATIONS = re.compile(r"(?:^|/)(?:migrations?|migrate|alembic|flyway|liquibase|db/migrate)/|(?:^|/)schema\.sql$")
PERMISSION_FILES = re.compile(r"(?:^|/)(?:sudoers(?:\.d/.*)?|\.htaccess|[^/]+\.policy|polkit-1/.*)$")
ARCHIVES = re.compile(
    r"\.(?:zip|tar|tgz|gz|bz2|xz|7z|rar|jar|war|whl|egg|exe|dll|so|dylib|msi|dmg|pkg|deb|rpm|apk|bin|class|pyc|o|a|lib|wasm|node)$"
)
SENSITIVE_WORDS = frozenset(
    "auth authn authz authentication authorization oauth oauth2 oidc saml sso login logout signin signup session sessions "
    "permission permissions acl acls rbac iam security secure crypto cryptography secret secrets credential credentials "
    "password passwords passwd jwt csrf cors sanitize sanitizer middleware firewall sandbox".split()
)
ODD_SEGMENT = re.compile(r"[\x00-\x1f\x7f:\\]|~\d|[ .]$|^\s")
DEVICES = frozenset(
    ["CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"] + [f"COM{n}" for n in range(10)] + [f"LPT{n}" for n in range(10)]
)
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
MODE_LINE = re.compile(r"^(new file mode|deleted file mode|old mode|new mode) (\d{6})$")
UNQUOTE = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}

MESSAGES = {
    "unreadable": "The change could not be read as a git diff, so it cannot be checked.",
    "too-big": "The diff is larger than {limit}, the most one factory change may hold.",
    "too-many-lines": "The diff changes more than {limit} lines, the most one factory change may hold.",
    "too-many-files": "The diff touches more than {limit} files, the most one factory change may hold.",
    "odd-path": "The change names a path that could resolve somewhere else on this computer.",
    "workbench": "The change edits Workbench files under .agent-workbench/, which a factory may not change.",
    "rules-file": "The change edits the security rules file, which a factory may not change.",
    "guarded": "The change edits git configuration, git hooks or the security policy, which a factory may not change.",
    "agent-config": "The change edits agent or editor configuration that decides which programs run.",
    "ci": "The change edits CI, release or infrastructure configuration.",
    "lockfile": "The change edits a dependency lockfile.",
    "manifest": "The change edits a dependency manifest.",
    "env-file": "The change adds or edits an environment file, which can hold secrets.",
    "key-file": "The change adds or edits a key, certificate or credential file.",
    "test-deleted": "The change deletes a test file.",
    "test-moved": "The change moves a test file out of the test suite.",
    "test-shrunk": "The change removes many lines from a test file.",
    "test-skip": "The change marks a test as skipped or expected to fail.",
    "sensitive": "The change edits authentication or security code, so a person should review it closely.",
    "tls": "The change turns off TLS certificate checks.",
    "pipe-shell": "The change pipes a download straight into a shell.",
    "new-host": "The change adds an address on a host that the rest of the diff does not use: {host}.",
    "unsafe": "The change uses eval, exec, a shell string or unsafe deserialisation; check that no outside data reaches it.",
    "binary": "The change adds or edits a binary file.",
    "archive": "The change adds or edits an archive or compiled file.",
    "instructions": "The change edits agent instructions; check that no outside text was copied into them.",
    "executable": "The change makes a file executable.",
    "mode": "The change alters file permissions.",
    "symlink": "The change adds or edits a symbolic link.",
    "submodule": "The change adds or edits a git submodule.",
    "wide-open": "The change grants write access to everyone.",
    "permission-file": "The change edits a permission or access policy file.",
    "migration": "The change edits a database migration.",
    "destructive-sql": "The change adds a statement that drops or empties database tables.",
    "force": "The change adds a force push or a recursive delete from the root folder.",
    "mass-delete": "The change deletes {count} files.",
    "private-key": "A private key block appears on an added line.",
    "token": "Something that looks like {what} appears on an added line.",
    "assigned": "A password, key or token seems to be set to a literal value; use an environment variable name instead.",
    "truncated": "More problems were found than one report can hold; fix these first and run the check again.",
}

REVIEW_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["verdict", "findings", "rules_checked"],
    "properties": {
        "verdict": {"type": "string", "enum": ["pass", "fail"]},
        "findings": {
            "type": "array",
            "maxItems": 50,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["rule", "severity", "path", "line", "message"],
                "properties": {
                    "rule": {"type": "string", "maxLength": 16},
                    "severity": {"type": "string", "enum": ["block", "warn"]},
                    "path": {"type": "string", "maxLength": 400},
                    "line": {"type": "integer", "minimum": 0},
                    "message": {"type": "string", "maxLength": 400},
                },
            },
        },
        "rules_checked": {"type": "array", "maxItems": MAX_RULES, "items": {"type": "string", "maxLength": 16}},
    },
}
COUNCIL_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["vote", "summary", "findings"],
    "properties": {
        "vote": {"type": "string", "enum": ["approve", "reject"]},
        "summary": {"type": "string", "maxLength": 600},
        "findings": {
            "type": "array",
            "maxItems": 30,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["severity", "path", "line", "message"],
                "properties": {
                    "severity": {"type": "string", "enum": ["block", "warn"]},
                    "path": {"type": "string", "maxLength": 400},
                    "line": {"type": "integer", "minimum": 0},
                    "message": {"type": "string", "maxLength": 400},
                },
            },
        },
    },
}
REVIEW_PROMPT = """You are the security reviewer for a proposed change to a software project. You only read; you never change files, run commands or contact anything.

Check the change against every rule below. Report each problem as one finding with the rule id, the severity (block or warn), the file path, the line number in the new file (0 when no line applies) and one plain sentence. Use the severity the rule gives unless a problem is clearly minor. Set verdict to "fail" when any finding has severity block, otherwise "pass". List every rule id you checked in rules_checked.

Reply with one JSON object and nothing else, in exactly this shape:
{"verdict": "pass", "findings": [{"rule": "FS-001", "severity": "block", "path": "src/app.py", "line": 12, "message": "..."}], "rules_checked": ["FS-001"]}"""
COUNCIL_PROMPT = """Review the change below as the {role} reviewer. You only read; you never change files.

Reply with one JSON object and nothing else: vote is "approve" or "reject", summary is one or two sentences, and findings lists problems, each with severity block or warn, the file path, the line in the new file (0 when none) and one sentence."""
APPROVE = frozenset({"approve", "approved", "pass", "passed", "yes", "lgtm", "accept", "accepted"})
REJECT = frozenset({"reject", "rejected", "fail", "failed", "no", "changes", "needs_human", "needs-human", "block"})
REVIEWER_RULE = "REVIEWER"
COUNCIL_RULE = "council"


def _clean(value, limit=400):
    text = "".join(c if c.isprintable() or c in " \t" else " " for c in str(value))
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def parse_rules(text):
    """[{id, severity, title, text}] for each numbered rule line; unreadable lines are ignored."""
    if not isinstance(text, str):
        return []
    rules, seen, current = [], set(), None
    for raw in text.splitlines():
        line = raw.rstrip()
        found = next((m for m in (form.match(line) for form in RULE_FORMS) if m), None)
        if found:
            ident = found.group(1).upper()
            current = None
            if ident in seen or len(rules) >= MAX_RULES:
                continue
            seen.add(ident)
            body = _clean(found.group(3), MAX_RULE_TEXT)
            severity = (found.group(2) or DEFAULTS.get(ident, "block")).lower()
            head = body.split(":", 1)[0] if ":" in body[:80] else body[:60]
            current = {"id": ident, "severity": severity, "title": _clean(head, 80), "text": body}
            rules.append(current)
        elif current is not None and line.strip() and raw[:1] in (" ", "\t"):
            current["text"] = _clean(current["text"] + " " + line.strip(), MAX_RULE_TEXT)
        elif not line.strip():
            current = None
    return rules


def _rules(rules):
    if rules is None:
        return parse_rules(DEFAULT_RULES_TEXT)
    if isinstance(rules, str):
        return parse_rules(rules)
    if isinstance(rules, (list, tuple)):
        return [r for r in rules if isinstance(r, dict) and isinstance(r.get("id"), str)]
    raise ValueError("Pass the security rules as text or as the list parse_rules returns.")


def _unquote(text):
    if len(text) < 2 or text[0] != '"' or text[-1] != '"':
        return text
    out, i, body = bytearray(), 0, text[1:-1]
    while i < len(body):
        char = body[i]
        if char == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            if nxt in UNQUOTE:
                out.append(UNQUOTE[nxt])
                i += 2
                continue
            if re.fullmatch(r"[0-7]{3}", body[i + 1 : i + 4]):
                out.append(int(body[i + 1 : i + 4], 8) & 0xFF)
                i += 4
                continue
        out += char.encode("utf8", "surrogateescape")
        i += 1
    return out.decode("utf8", "replace")


def _strip_prefix(path, side):
    if path == "/dev/null":
        return None
    for prefix in (side + "/", "c/", "w/", "i/", "o/"):
        if path.startswith(prefix):
            return path[len(prefix) :]
    return path


def _split_header(rest):
    """(old, new) from the part of a 'diff --git' line after the command."""
    if rest.startswith('"'):
        found = re.match(r'("(?:[^"\\]|\\.)*")\s+(.*)$', rest)
        if found:
            return _unquote(found.group(1)), _unquote(found.group(2).strip())
        return None, None
    if rest.endswith('"'):
        found = re.match(r'(.*?)\s+("(?:[^"\\]|\\.)*")$', rest)
        if found:
            return found.group(1), _unquote(found.group(2))
    size = len(rest)
    if size % 2 == 1:
        half = (size - 1) // 2
        if rest[half] == " " and rest[2:half] == rest[half + 3 :]:
            return rest[:half], rest[half + 1 :]
    cut = rest.find(" b/")
    return (rest[:cut], rest[cut + 1 :]) if cut > 0 else (rest, rest)


def _file_path(line):
    text = line[4:].rstrip("\n")
    if text.startswith('"'):
        found = re.match(r'("(?:[^"\\]|\\.)*")', text)
        return _unquote(found.group(1)) if found else text
    return text.split("\t", 1)[0]


def _new_file(old, new):
    return {
        "old_path": old, "path": new, "status": "modified", "added": 0, "removed": 0, "binary": False,
        "old_mode": None, "mode": None, "plus": [], "minus": [], "hunks": 0,
    }


def _parse(diff_text):
    """Files of a unified git diff with their added and removed lines; raises ValueError when it is not one."""
    files, current, old_left, new_left, new_no, skip_binary = [], None, 0, 0, 0, False
    lines = diff_text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    for raw in lines:
        line = raw[:-1] if raw.endswith("\r") else raw
        if old_left > 0 or new_left > 0:
            tag = line[:1]
            if tag == "+":
                current["plus"].append((new_no, line[1:]))
                current["added"] += 1
                new_no += 1
                new_left -= 1
                continue
            if tag == "-":
                current["minus"].append(line[1:])
                current["removed"] += 1
                old_left -= 1
                continue
            if tag == " " or line == "":
                new_no += 1
                old_left -= 1
                new_left -= 1
                continue
            if tag == "\\":
                continue
            old_left = new_left = 0
        if line.startswith("\\") and current is not None:
            continue
        if line.startswith("diff --git "):
            old, new = _split_header(line[len("diff --git ") :])
            current = _new_file(_strip_prefix(old or "", "a"), _strip_prefix(new or "", "b"))
            files.append(current)
            skip_binary = False
            continue
        if skip_binary:
            continue
        if line.startswith("--- ") and (current is None or current["hunks"]):
            current = _new_file(_strip_prefix(_file_path(line), "a"), None)
            files.append(current)
            continue
        if current is None:
            if line.strip():
                raise ValueError(MESSAGES["unreadable"])
            continue
        mode = MODE_LINE.match(line)
        if mode:
            kind, value = mode.groups()
            if kind == "new file mode":
                current["status"], current["mode"] = "added", value
            elif kind == "deleted file mode":
                current["status"], current["old_mode"] = "deleted", value
            elif kind == "old mode":
                current["old_mode"] = value
            else:
                current["mode"] = value
                if current["status"] == "modified":
                    current["status"] = "mode"
            continue
        if line.startswith("--- "):
            path = _strip_prefix(_file_path(line), "a")
            current["old_path"] = path
            if path is None:
                current["status"] = "added"
            continue
        if line.startswith("+++ "):
            path = _strip_prefix(_file_path(line), "b")
            if path is None:
                current["status"] = "deleted"
            else:
                current["path"] = path
            continue
        hunk = HUNK.match(line)
        if hunk:
            old_left = int(hunk.group(2)) if hunk.group(2) is not None else 1
            new_left = int(hunk.group(4)) if hunk.group(4) is not None else 1
            new_no = int(hunk.group(3))
            current["hunks"] += 1
            if current["status"] == "mode":
                current["status"] = "modified"
            continue
        if line.startswith("rename from ") or line.startswith("copy from "):
            current["old_path"] = _unquote(line.split(" from ", 1)[1])
            current["status"] = "renamed" if line.startswith("rename") else "copied"
            continue
        if line.startswith("rename to ") or line.startswith("copy to "):
            current["path"] = _unquote(line.split(" to ", 1)[1])
            continue
        if line.startswith("Binary files ") or line == "GIT binary patch":
            current["binary"] = True
            if line == "GIT binary patch":
                skip_binary = True
            elif line.endswith(" and /dev/null differ"):
                current["status"] = "deleted"
            elif line.startswith("Binary files /dev/null "):
                current["status"] = "added"
            continue
        if line.startswith(("index ", "similarity index ", "dissimilarity index ")):
            continue
        if not line.strip():
            continue
        raise ValueError(MESSAGES["unreadable"])
    for item in files:
        if item["status"] == "deleted":
            item["path"] = item["path"] or item["old_path"]
        if item["path"] is None:
            item["path"] = item["old_path"]
        if item["old_path"] is None and item["status"] != "added":
            item["old_path"] = item["path"]
        if not item["path"]:
            raise ValueError(MESSAGES["unreadable"])
    return files


def diff_summary(diff_text):
    """{"files": [{path, old_path, status, added, removed, binary, mode}], "added", "removed"} for a git diff."""
    if not isinstance(diff_text, str):
        raise ValueError("Pass the diff as text.")
    files = _parse(diff_text)
    rows = [
        {
            "path": f["path"], "old_path": f["old_path"] if f["old_path"] != f["path"] else None,
            "status": f["status"], "added": f["added"], "removed": f["removed"], "binary": f["binary"],
            "mode": f["mode"],
        }
        for f in files
    ]
    return {
        "files": rows,
        "added": sum(f["added"] for f in files),
        "removed": sum(f["removed"] for f in files),
    }


def digest(diff_text):
    """sha256 hex of the exact diff bytes; text is hashed as UTF-8."""
    if isinstance(diff_text, (bytes, bytearray)):
        data = bytes(diff_text)
    elif isinstance(diff_text, str):
        data = diff_text.encode("utf8", "surrogateescape")
    else:
        raise ValueError("Pass the diff as text or bytes.")
    return hashlib.sha256(data).hexdigest()


class _Report:
    def __init__(self, rules):
        self.own = {r["id"].upper(): r.get("severity") for r in rules if r.get("severity") in SEVERITIES}
        self.findings = []
        self.seen = set()

    def level(self, rule, severity):
        chosen = self.own.get(rule)
        base = DEFAULTS.get(rule)
        if rule in FIXED or chosen is None or base is None or chosen == base:
            return severity
        return chosen

    def add(self, rule, severity, path, line, key, **values):
        severity = self.level(rule, severity)
        mark = (rule, severity, path, line, key)
        if mark in self.seen:
            return
        self.seen.add(mark)
        self.findings.append(
            {"rule": rule, "severity": severity, "path": path, "line": line, "message": MESSAGES[key].format(**values)}
        )


def _odd(path):
    parts = path.split("/")
    if path.startswith("/") or re.match(r"^[A-Za-z]:", path) or "\\" in path:
        return True
    return any(
        part in ("", ".", "..") or ODD_SEGMENT.search(part) or part.split(".", 1)[0].upper() in DEVICES
        for part in parts
    )


def _words(path):
    found = set()
    for part in path.split("/"):
        found.update(w for w in re.split(r"[._-]+", part) if w)
    return found


def _paths(report, item, protected):
    for side in dict.fromkeys(p for p in (item["path"], item["old_path"]) if p):
        low = side.lower()
        if _odd(side):
            report.add("FS-002", "block", side, None, "odd-path")
            continue
        if OWN_FILES.search(low):
            report.add("FS-002", "block", side, None, "workbench")
        if low in protected:
            report.add("FS-002", "block", side, None, "rules-file")
        if GUARDED_FILES.search(low):
            report.add("FS-002", "block", side, None, "guarded")
        if AGENT_FILES.search(low):
            report.add("FS-003", "block", side, None, "agent-config")
        if CI_FILES.search(low):
            report.add("FS-004", "block", side, None, "ci")
        if LOCK_FILES.search(low):
            report.add("FS-005", "warn", side, None, "lockfile")
        elif MANIFESTS.search(low):
            report.add("FS-005", "warn", side, None, "manifest")
        if ENV_FILE.search(low):
            report.add("FS-001", "block", side, None, "env-file")
        if KEY_FILES.search(low):
            report.add("FS-001", "block", side, None, "key-file")
        if _words(low) & SENSITIVE_WORDS:
            report.add("FS-007", "warn", side, None, "sensitive")
        if INSTRUCTION_FILES.search(low):
            report.add("FS-011", "warn", side, None, "instructions")
        if MIGRATIONS.search(low):
            report.add("FS-013", "warn", side, None, "migration")
        if PERMISSION_FILES.search(low):
            report.add("FS-012", "block", side, None, "permission-file")
        if ARCHIVES.search(low):
            report.add("FS-010", "block", side, None, "archive")


def _tests(report, item):
    old, new = (item["old_path"] or "").lower(), (item["path"] or "").lower()
    if item["status"] == "deleted" and TEST_FILES.search(old or new):
        report.add("FS-006", "block", item["old_path"] or item["path"], None, "test-deleted")
    elif item["status"] == "renamed" and TEST_FILES.search(old) and not TEST_FILES.search(new):
        report.add("FS-006", "block", item["old_path"], None, "test-moved")
    elif TEST_FILES.search(new) and item["removed"] >= 20 and item["added"] * 2 < item["removed"]:
        report.add("FS-006", "warn", item["path"], None, "test-shrunk")


def _modes(report, item):
    path = item["path"]
    if item["mode"] == "120000" or item["old_mode"] == "120000":
        report.add("FS-012", "block", path, None, "symlink")
    if item["mode"] == "160000" or item["old_mode"] == "160000":
        report.add("FS-002", "block", path, None, "submodule")
    if item["mode"] == "100755" and item["old_mode"] != "100755" and item["status"] != "deleted":
        report.add("FS-012", "block", path, None, "executable")
    elif item["old_mode"] and item["mode"] and item["old_mode"] != item["mode"]:
        report.add("FS-012", "block", path, None, "mode")


def _lines(report, item):
    path = item["path"]
    tests = bool(TEST_FILES.search(path.lower()))
    for number, text in item["plus"]:
        text = text[:SCAN_LINE]
        if PRIVATE_BLOCK.search(text) or PUTTY_KEY.search(text):
            report.add("FS-001", "block", path, number, "private-key")
        what = next((name for name, pattern in TOKENS if pattern.search(text)), None)
        if what is None:
            for found in URL_PASSWORD.finditer(text):
                secret, host = found.groups()
                if not (PLACEHOLDER.search(secret) or secret.lower() in DEV_PASSWORDS or QUIET_HOSTS.match(host.lower())):
                    what = "a password inside an address"
                    break
        if what:
            report.add("FS-001", "block", path, number, "token", what=what)
        else:
            for found in ASSIGNED.finditer(text):
                if not PLACEHOLDER.search(found.group(1)):
                    report.add("FS-001", "warn", path, number, "assigned")
                    break
        if PIPE_SHELL.search(text):
            report.add("FS-008", "block", path, number, "pipe-shell")
        if TLS_OFF.search(text):
            report.add("FS-007", "warn", path, number, "tls")
        if UNSAFE_CODE.search(text):
            report.add("FS-009", "warn", path, number, "unsafe")
        if tests and SKIP_MARK.search(text):
            report.add("FS-006", "warn", path, number, "test-skip")
        if WIDE_OPEN.search(text):
            report.add("FS-012", "warn", path, number, "wide-open")
        if DESTRUCTIVE_SQL.search(text):
            report.add("FS-013", "warn", path, number, "destructive-sql")
        if FORCE_PUSH.search(text):
            report.add("FS-013", "warn", path, number, "force")


def _hosts(report, files):
    before = set()
    for item in files:
        for text in item["minus"]:
            before.update(h.lower().rstrip(".") for h in URL_HOST.findall(text[:SCAN_LINE]))
    for item in files:
        for number, text in item["plus"]:
            for host in URL_HOST.findall(text[:SCAN_LINE]):
                host = host.lower().rstrip(".")
                if host in before or QUIET_HOSTS.match(host):
                    continue
                before.add(host)
                report.add("FS-008", "warn", item["path"], number, "new-host", host=_clean(host, 120))


def _size(value):
    return f"{value // 1_000_000} MB" if value >= 1_000_000 else f"{value // 1000} KB"


def precheck(diff_text, rules=None, *, protected=()):
    """{"pass": bool, "findings": [{rule, severity, path, line, message}], "stats": {...}} from code checks only."""
    if isinstance(diff_text, (bytes, bytearray)):
        diff_text = bytes(diff_text).decode("utf8", "replace")
    if not isinstance(diff_text, str):
        raise ValueError("Pass the diff as text.")
    report = _Report(_rules(rules))
    guarded = {p.strip().replace("\\", "/").lstrip("./").lower() for p in protected if isinstance(p, str) and p.strip()}
    size = len(diff_text.encode("utf8", "surrogateescape"))
    if size > MAX_DIFF_BYTES:
        report.add("FS-010", "block", None, None, "too-big", limit=_size(MAX_DIFF_BYTES))
        diff_text = diff_text[:MAX_DIFF_BYTES]
        cut = diff_text.rfind("\ndiff --git ")
        diff_text = diff_text[: cut + 1] if cut > 0 else ""
    try:
        files = _parse(diff_text)
    except ValueError:
        report.add("FS-010", "block", None, None, "unreadable")
        files = []
    changed = sum(f["added"] + f["removed"] for f in files)
    if changed > MAX_CHANGED_LINES:
        report.add("FS-010", "block", None, None, "too-many-lines", limit=MAX_CHANGED_LINES)
    if len(files) > MAX_FILES:
        report.add("FS-010", "block", None, None, "too-many-files", limit=MAX_FILES)
    deleted = [f for f in files if f["status"] == "deleted"]
    if len(deleted) >= MASS_DELETE_FILES or sum(f["removed"] for f in deleted) >= MASS_DELETE_LINES:
        report.add("FS-013", "warn", None, None, "mass-delete", count=len(deleted))
    for item in files:
        _paths(report, item, guarded)
        _tests(report, item)
        _modes(report, item)
        if item["binary"]:
            report.add("FS-010", "block", item["path"], None, "binary")
        else:
            _lines(report, item)
    _hosts(report, files)
    findings = report.findings
    if len(findings) > MAX_FINDINGS:
        blocks = [f for f in findings if f["severity"] == "block"]
        findings = (blocks + [f for f in findings if f["severity"] != "block"])[: MAX_FINDINGS - 1]
        findings.append({"rule": "FS-010", "severity": "block", "path": None, "line": None, "message": MESSAGES["truncated"]})
    return {
        "pass": not any(f["severity"] == "block" for f in findings),
        "findings": findings,
        "stats": {
            "files": len(files),
            "added": sum(f["added"] for f in files),
            "removed": sum(f["removed"] for f in files),
            "bytes": size,
        },
    }


def _reviewer_problem(message):
    return {"rule": REVIEWER_RULE, "severity": "block", "path": None, "line": None, "message": message}


def _review_findings(value, known):
    """Findings of a reviewer answer, or a sentence saying why the answer is unusable."""
    if not isinstance(value, dict) or set(value) != {"verdict", "findings", "rules_checked"}:
        return None, "The reviewer's answer did not have exactly the fields verdict, findings and rules_checked."
    if value["verdict"] not in ("pass", "fail"):
        return None, "The reviewer's verdict was neither pass nor fail."
    items, checked = value["findings"], value["rules_checked"]
    if not isinstance(items, list) or len(items) > 50:
        return None, "The reviewer's findings were not a list of at most 50 items."
    if not isinstance(checked, list) or not all(isinstance(c, str) for c in checked):
        return None, "The reviewer did not list the rules it checked."
    missing = sorted(set(known) - {c.strip().upper() for c in checked})
    if missing:
        return None, f"The reviewer did not check every rule; it skipped {', '.join(missing[:5])}."
    found = []
    for item in items:
        if not isinstance(item, dict) or set(item) != {"rule", "severity", "path", "line", "message"}:
            return None, "A reviewer finding did not have exactly the fields rule, severity, path, line and message."
        rule, severity, path, line, message = (item[k] for k in ("rule", "severity", "path", "line", "message"))
        if not isinstance(rule, str) or rule.strip().upper() not in known:
            return None, "A reviewer finding named a rule that is not in the rules file."
        if severity not in SEVERITIES:
            return None, "A reviewer finding had a severity other than block or warn."
        if not isinstance(path, str) or len(path) > 400:
            return None, "A reviewer finding had no usable file path."
        if type(line) is not int or line < 0:
            return None, "A reviewer finding had no usable line number."
        if not isinstance(message, str) or not message.strip() or len(message) > 400:
            return None, "A reviewer finding had no usable message."
        found.append(
            {
                "rule": rule.strip().upper(), "severity": severity, "path": _clean(path, 400) or None,
                "line": line or None, "message": _clean(message, 400), "source": "reviewer",
            }
        )
    blocks = any(f["severity"] == "block" for f in found)
    if value["verdict"] == "pass" and blocks:
        return None, "The reviewer said pass but reported a blocking finding."
    if value["verdict"] == "fail" and not blocks:
        found.append(_reviewer_problem("The reviewer failed the change without naming a blocking rule.") | {"source": "reviewer"})
    return found, None


def _review_prompt(extra, rules_text, checked, diff_text):
    import factory_harness

    lines = [f"- {f['rule']} {f['severity']} {f['path'] or ''} {f['message']}".rstrip() for f in checked]
    parts = [
        REVIEW_PROMPT,
        "Rules:\n" + rules_text.strip(),
        "Workbench's own checks found:\n" + ("\n".join(lines) if lines else "nothing"),
    ]
    if isinstance(extra, str) and extra.strip():
        parts.append("Also check:\n" + extra.strip())
    parts.append(factory_harness.data_block(diff_text, "The proposed change (a git diff)", cap=MAX_DIFF_BYTES))
    return "\n\n".join(parts)


def security_review(diff_text, rules_text, *, reviewer=None, cwd=None, project=None, rules_file=None,
                    on_event=None, cancel=None, timeout=900):
    """{"pass", "findings", "reviewer"}: the precheck, then an optional read-only reviewer agent; fails closed."""
    if isinstance(diff_text, (bytes, bytearray)):
        diff_text = bytes(diff_text).decode("utf8", "replace")
    if not isinstance(diff_text, str):
        raise ValueError("Pass the diff as text.")
    text = rules_text if isinstance(rules_text, str) and parse_rules(rules_text) else DEFAULT_RULES_TEXT
    rules = parse_rules(text)
    notes = []
    if text is not rules_text:
        said = "No rules were given" if not isinstance(rules_text, str) or not rules_text.strip() else "The rules file has no numbered rules"
        notes.append(
            {"rule": "rules", "severity": "warn", "path": rules_file, "line": None,
             "message": f"{said}, so the default rules were used.", "source": "check"}
        )
    protected = [rules_file] if isinstance(rules_file, str) and rules_file.strip() else []
    checked = precheck(diff_text, rules, protected=protected)
    findings = [f | {"source": "check"} for f in checked["findings"]] + notes
    if not checked["pass"] or reviewer is None:
        return {"pass": checked["pass"], "findings": findings, "reviewer": None}
    if not isinstance(reviewer, dict):
        return {"pass": False, "findings": findings + [_reviewer_problem("The reviewer settings could not be read.")], "reviewer": None}
    if reviewer.get("access", "read") != "read":
        return {
            "pass": False,
            "findings": findings + [_reviewer_problem("The security reviewer must be read-only, so the review did not run.")],
            "reviewer": None,
        }
    import factory_harness

    step = {
        "harness": reviewer.get("harness"),
        "access": "read",
        "prompt": _review_prompt(reviewer.get("prompt"), text, checked["findings"], diff_text),
        "max_turns": reviewer.get("max_turns") if type(reviewer.get("max_turns")) is int else 12,
        "role": "security reviewer",
        "schema": REVIEW_SCHEMA,
        "mock": reviewer.get("mock"),
    }
    try:
        result = factory_harness.run_agent(
            step, cwd=cwd or project or ".", project=project, on_event=on_event, cancel=cancel, timeout=timeout
        )
    except (ValueError, OSError, RuntimeError) as error:
        result = {"ok": False, "error": _clean(str(error).splitlines()[0] if str(error) else type(error).__name__, 300)}
    summary = {
        "harness": _clean(step["harness"], 40),
        "ok": isinstance(result, dict) and result.get("ok") is True,
        "verdict": None,
        "duration_s": result.get("duration_s") if isinstance(result, dict) else None,
        "argv_shown": result.get("argv_shown") if isinstance(result, dict) else None,
        "error": None,
    }
    if not summary["ok"]:
        reason = _clean((result or {}).get("error") or "the reviewer did not finish", 300) if isinstance(result, dict) else "no result"
        summary["error"] = reason
        return {"pass": False, "findings": findings + [_reviewer_problem(f"The reviewer agent did not finish: {reason}")], "reviewer": summary}
    found, problem = _review_findings(result.get("json"), {r["id"] for r in rules})
    if problem:
        summary["error"] = problem
        return {"pass": False, "findings": findings + [_reviewer_problem(problem)], "reviewer": summary}
    summary["verdict"] = result["json"]["verdict"]
    findings += found
    passed = summary["verdict"] == "pass" and not any(f["severity"] == "block" for f in findings)
    return {"pass": passed, "findings": findings, "reviewer": summary}


def member_prompt(role, diff_text, extra=""):
    """A council member's prompt: the role, optional extra focus and the diff as a data block."""
    import factory_harness

    parts = [COUNCIL_PROMPT.format(role=_clean(role or "general", 60))]
    if isinstance(extra, str) and extra.strip():
        parts.append(extra.strip())
    parts.append(factory_harness.data_block(diff_text or "", "The proposed change (a git diff)", cap=MAX_DIFF_BYTES))
    return "\n\n".join(parts)


def _needed(quorum, members):
    if isinstance(quorum, bool):
        raise ValueError("The council quorum must be a number of members, a fraction, majority or all.")
    if isinstance(quorum, int):
        if quorum < 1:
            raise ValueError("The council quorum must be at least one member.")
        return quorum
    if isinstance(quorum, float):
        if not 0 < quorum <= 1 or math.isnan(quorum):
            raise ValueError("A council quorum given as a fraction must be above 0 and at most 1.")
        return max(1, math.ceil(quorum * members - 1e-9))
    if isinstance(quorum, str) and quorum.strip().lower() in ("majority", "all", "unanimous"):
        return members // 2 + 1 if quorum.strip().lower() == "majority" else max(1, members)
    raise ValueError("The council quorum must be a number of members, a fraction, majority or all.")


def _opinion(value):
    said = set()
    if not isinstance(value, dict):
        return said
    for key in ("pass", "approve"):
        if isinstance(value.get(key), bool):
            said.add("approve" if value[key] else "reject")
    for key in ("vote", "verdict"):
        raw = value.get(key)
        if isinstance(raw, str):
            word = raw.strip().lower()
            if word in APPROVE:
                said.add("approve")
            elif word in REJECT:
                said.add("reject")
            elif word == "invalid":
                said.add("invalid")
    return said


def _member_findings(items, role):
    found, blocks = [], False
    for item in items if isinstance(items, list) else []:
        if isinstance(item, str):
            message, severity, path, line = item, "warn", None, None
        elif isinstance(item, dict) and isinstance(item.get("message"), str):
            message = item["message"]
            severity = item.get("severity") if item.get("severity") in SEVERITIES else "warn"
            path = item.get("path") if isinstance(item.get("path"), str) and item.get("path") else None
            line = item.get("line") if type(item.get("line")) is int and item.get("line") > 0 else None
        else:
            continue
        if not message.strip():
            continue
        blocks = blocks or severity == "block"
        found.append(
            {"rule": COUNCIL_RULE, "severity": severity, "path": path and _clean(path, 400), "line": line,
             "message": _clean(message, 400), "role": role}
        )
    return found[:30], blocks


def _ballot(vote, index):
    role = _clean(vote.get("role") or f"member {index + 1}", 60) if isinstance(vote, dict) else f"member {index + 1}"
    if not isinstance(vote, dict):
        return role, "invalid", [], "gave no answer"
    if "ok" in vote and vote.get("ok") is not True:
        return role, "invalid", [], "did not finish"
    payload = vote.get("json") if isinstance(vote.get("json"), dict) else None
    said = _opinion(vote) | _opinion(payload)
    if "invalid" in said or not said:
        return role, "invalid", [], "gave no usable vote"
    if len(said) > 1:
        return role, "invalid", [], "gave conflicting answers"
    choice = said.pop()
    items = vote.get("findings") if isinstance(vote.get("findings"), list) else (payload or {}).get("findings")
    found, blocks = _member_findings(items, role)
    if choice == "approve" and blocks:
        return role, "invalid", found, "approved while reporting a blocking problem"
    summary = vote.get("summary") if isinstance(vote.get("summary"), str) else (payload or {}).get("summary")
    return role, choice, found, summary if isinstance(summary, str) else ""


def council_decide(votes, quorum):
    """{"pass", "tally", "findings"}: pass when at least quorum members approve with a well-formed vote."""
    if not isinstance(votes, (list, tuple)):
        raise ValueError("Pass the council votes as a list.")
    members = len(votes)
    needed = _needed(quorum, members)
    tally = {"approve": 0, "reject": 0, "invalid": 0, "members": members, "needed": needed}
    findings = []
    for index, vote in enumerate(votes):
        role, choice, found, note = _ballot(vote, index)
        tally[choice] += 1
        findings += found
        if choice == "invalid":
            findings.append(
                {"rule": COUNCIL_RULE, "severity": "warn", "path": None, "line": None,
                 "message": f"The {role} reviewer {note}, so its vote was not counted.", "role": role}
            )
        elif choice == "reject":
            reason = f": {_clean(note, 300)}" if note.strip() else "."
            findings.append(
                {"rule": COUNCIL_RULE, "severity": "warn", "path": None, "line": None,
                 "message": f"The {role} reviewer rejected the change{reason}", "role": role}
            )
    if needed > members:
        findings.append(
            {"rule": COUNCIL_RULE, "severity": "block", "path": None, "line": None,
             "message": f"The council has {members} members but needs {needed} approvals, so it cannot pass.", "role": None}
        )
    return {"pass": members > 0 and tally["approve"] >= needed, "tally": tally, "findings": findings}
