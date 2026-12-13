"""workflow_guard.py -- B34 A4 (audit B33a M2): the WHOLE CI workflow is pinned, plus semantic checks.

1. Baseline: .github/workflow_baseline.txt (guarded zone) lists `<sha256> <path>` for every file of .github/workflows/.
   A workflow file whose sha256 differs from its baseline line, a workflow file without a line, or a line without a
   file = problem. A real change of the workflow therefore touches two guarded files (the workflow and the baseline),
   both need signed consent lines (src/consent_sig.py) -- the baseline is not an allow list, it cannot be "allowed".
2. Semantics (each job, each step; a minimal parser of the GitHub workflow layout, standard library only; a layout it
   does not understand = problem, fail-closed):
   - no `continue-on-error` anywhere;
   - every step that runs pytest returns pytest's own exit code: the pytest command line is followed by the capture
     (`set PYTEST_RC=%ERRORLEVEL%` for cmd, `PYTEST_RC=$?` for bash), then only `type` / `cat` of reports, then the
     last line `exit /b %PYTEST_RC%` / `exit $PYTEST_RC`;
   - no swallowing in ANY run step: `exit 0`, `exit /b 0`, `|| true`, `|| :`, `|| exit`, `sys.exit(0)`,
     `os._exit(0)`, `$LASTEXITCODE = 0`; `set +e` only in a step that captures `<VAR>=$?` and ends with `exit $<VAR>`;
   - between the first pytest step of a job and its "Upload test reports" step no step may write a `*.xml` (redirect,
     Out-File / Set-Content / Add-Content, .Save(, WriteAll, open(..., 'w'/'a'), sed -i, tee, copy / move / remove)
     and no `uses:` step may run there;
   - every `uses:` is pinned to a full 40-hex commit SHA.
Only the standard library."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Iterable

BASELINE = ".github/workflow_baseline.txt"
WF_MAIN = ".github/workflows/pytest.yml"
WF_PREFIX = ".github/workflows/"
UPLOAD_STEP = "Upload test reports"
_BASE_RE = re.compile(r"^([0-9a-f]{64})\s+(\S+)$")
_PYTEST_RE = re.compile(r"(-m\s+pytest\b|^pytest\b|[\\/]pytest(\.exe)?\b|\bpy\.test\b|pytest\.main\b|%\w+%\s*>)")
_SWALLOW = [(re.compile(r"(^|[\s;&|])exit\s+(/b\s+)?0+(\s|$|;)", re.I), "exit 0"),
            (re.compile(r"\|\|"), "||"),
            (re.compile(r"\s&\s|\s&&\s"), "& chaining"),
            (re.compile(r"\|\s*tee\b"), "| tee"),
            (re.compile(r"sys\.exit\(\s*\)|raise\s+SystemExit\b"), "sys.exit() / SystemExit"),
            (re.compile(r"sys\.exit\(\s*0\s*\)"), "sys.exit(0)"),
            (re.compile(r"os\._exit\(\s*0\s*\)"), "os._exit(0)"),
            (re.compile(r"\$LASTEXITCODE\s*=\s*0", re.I), "$LASTEXITCODE = 0"),
            (re.compile(r"\$global:LASTEXITCODE\s*=", re.I), "$global:LASTEXITCODE ="),
            (re.compile(r"--now\b"), "--now (the checker clock is the runner's own)"),
            (re.compile(r"(^|\s)set\s+\+e\b"), "set +e")]
_XML_WRITE = re.compile(r"(>>?\s*\S*\.xml|Out-File|Set-Content|Add-Content|\.Save\(|WriteAll|sed\s+-i|\btee\b|"
                        r"\bcp\b|\bcopy\b|\bmv\b|\bmove\b|Copy-Item|Move-Item|Remove-Item|Rename-Item|New-Item|\brm\b|"
                        r"\bdel\b|open\([^)]*['\"][wa]b?\+?['\"])", re.I)
_SHA40 = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def parse_baseline(text: str) -> tuple:
    out, errs = {}, []
    for i, raw in enumerate((text or "").splitlines(), start=1):
        ln = raw.strip()
        if not ln or ln.startswith("#"):
            continue
        m = _BASE_RE.match(ln)
        if not m:
            errs.append(f"baseline line {i}: '<sha256> <path>'")
            continue
        if m.group(2) in out:
            errs.append(f"baseline line {i}: duplicate path")
            continue
        out[m.group(2)] = m.group(1)
    return out, errs


def check_baseline(files: dict, baseline_text) -> list:
    """files: {path: bytes} of .github/workflows/*; baseline_text: text of the baseline or None -> problems."""
    if baseline_text is None:
        return [f"no {BASELINE}"] if files else []        # no workflow at all: nothing to pin (deleting one = guarded_change)
    base, errs = parse_baseline(baseline_text)
    probs = list(errs)
    for p, b in sorted(files.items()):
        if p not in base:
            probs.append(f"{p}: no baseline line")
        elif base[p] != sha256(b):
            probs.append(f"{p}: sha256 {sha256(b)[:12]} != baseline {base[p][:12]}")
    for p in sorted(set(base) - set(files)):
        probs.append(f"{p}: baseline line without a file")
    return probs


# ---------------------------------------------------------------- minimal workflow parser
def _indent(s: str) -> int:
    return len(s) - len(s.lstrip(" "))


def parse_steps(text: str) -> tuple:
    """-> ({job: [step dict(name, shell, run, uses, keys)]}, [problems]). Only the layout of jobs/<job>/steps."""
    lines = text.replace("\r\n", "\n").split("\n")
    jobs, probs = {}, []
    i, n = 0, len(lines)
    while i < n and lines[i].rstrip() != "jobs:":
        i += 1
    if i >= n:
        return {}, ["no 'jobs:' block"]
    i += 1
    job, steps, step, step_ind = None, None, None, None
    while i < n:
        raw = lines[i]
        s = raw.strip()
        if not s or s.startswith("#"):
            i += 1
            continue
        ind = _indent(raw)
        if ind == 0:
            probs.append(f"line {i + 1}: top-level key after jobs")
            break
        if ind == 2 and s.endswith(":"):
            job = s[:-1].strip()
            jobs[job] = steps = []
            step = None
            i += 1
            continue
        if job is None:
            probs.append(f"line {i + 1}: content outside a job")
            i += 1
            continue
        if s == "steps:":
            step_ind = None
            i += 1
            continue
        if s.startswith("- ") and (step_ind is None or ind == step_ind):
            step_ind = ind
            step = {"name": "", "shell": "", "run": "", "uses": "", "keys": set(), "line": i + 1}
            steps.append(step)
            s = s[2:].strip()
            ind = ind + 2
        elif step is not None and step_ind is not None and ind <= step_ind:
            step = None
        if step is not None and ind == step_ind + 2:
            key, _, val = s.partition(":")
            key, val = key.strip(), val.strip()
            step["keys"].add(key)
            if key == "run":
                if val in ("|", "|-", ">", ">-"):
                    body = []
                    j = i + 1
                    while j < n and (not lines[j].strip() or _indent(lines[j]) > ind):
                        body.append(lines[j][ind + 2:] if _indent(lines[j]) >= ind + 2 else lines[j].strip())
                        j += 1
                    while body and not body[-1].strip():
                        body.pop()
                    step["run"] = "\n".join(body)
                    i = j
                    continue
                step["run"] = val
            elif key in ("name", "shell", "uses"):
                step[key] = val.split(" #", 1)[0].strip().strip("'\"")
        elif "continue-on-error" in s:
            probs.append(f"line {i + 1}: continue-on-error")
        i += 1
    if not jobs:
        probs.append("no jobs parsed")
    return jobs, probs


def _code_lines(run: str) -> list:
    return [ln.strip() for ln in run.splitlines() if ln.strip() and not ln.strip().startswith(("#", "rem ", "REM "))]


def _pytest_step_problems(st: dict) -> list:
    code = _code_lines(st["run"])
    idx = [k for k, ln in enumerate(code) if _PYTEST_RE.search(ln)]
    name = st["name"] or f"step@{st['line']}"
    if len(idx) != 1:
        return [f"{name}: {len(idx)} pytest command lines (exactly 1 expected)"]
    k = idx[0]
    sh = st["shell"]
    if sh == "cmd":
        cap, last = "set PYTEST_RC=%ERRORLEVEL%", "exit /b %PYTEST_RC%"
    elif sh == "bash":
        cap, last = "PYTEST_RC=$?", "exit $PYTEST_RC"
    else:
        return [f"{name}: pytest step with shell '{sh}' (cmd or bash expected)"]
    probs = []
    if k + 1 >= len(code) or code[k + 1] != cap:
        probs.append(f"{name}: the line after pytest must be '{cap}'")
    if code[-1] != last:
        probs.append(f"{name}: the last line must be '{last}'")
    mid = code[k + 2:-1]
    if any(not re.match(r"^(type|cat)\s+[\w.]+$", m) for m in mid):
        probs.append(f"{name}: only 'type'/'cat' of a report between the capture and the exit")
    if sum(1 for ln in code if "PYTEST_RC" in ln and ln not in (cap, last)) and code[-1] == last:
        probs.append(f"{name}: PYTEST_RC used outside the capture and the exit")
    pre = code[:k]
    if sh == "bash" and any(p != "set +e" for p in pre):
        probs.append(f"{name}: only 'set +e' may precede pytest")
    if sh == "cmd" and pre:
        probs.append(f"{name}: nothing may precede pytest")
    return probs


def check_semantics(text: str, structure: bool = True) -> list:
    """Rules of the text + (B34 attempt 2) the pinned structure of the main workflow (check_structure with PINS)."""
    probs = _rules(text)
    if structure and WF_MAIN in PINS:
        probs += check_structure(text, PINS[WF_MAIN])
    return probs


# B34 attempt 3 (fix 3, review 4.4 M-B): the environment of every later step and the package set are part of the object
TOP_KEYS_OK = ("name", "on", "permissions", "concurrency", "jobs")
CONCURRENCY_OK = ("group: pytest-${{ github.sha }}", "cancel-in-progress: false")
PIP_LINE = ("python -m pip install -c requirements.lock -r requirements.txt pytest pillow pypdf scipy python-docx "
            "openpyxl pyloudnorm PyQt6 pymupdf pytest-xdist")
_ENV_FILE_RE = re.compile(r"GITHUB_ENV|GITHUB_PATH|GITHUB_OUTPUT|GITHUB_STATE", re.I)
_ENV_VAR_RE = re.compile(r"\b(PYTEST_ADDOPTS|PYTEST_PLUGINS|PYTEST_DISABLE_PLUGIN_AUTOLOAD|PYTHONPATH|PYTHONSTARTUP|"
                         r"PYTHONHOME|PYTHONSAFEPATH|PYTHONNOUSERSITE|PYTHONUSERBASE|PIP_[A-Z_]+|PYTHONWARNINGS)\b")
_PIP_RE = re.compile(r"\bpip(3)?(\.exe)?\s+install\b|-m\s+pip\b|\buv\s+pip\b|\beasy_install\b|\bconda\s+install\b", re.I)
# B39 Windows split slice 1 (Operator Q2=[1]): exactly ONE next install line is pre-accepted -- the pinned set plus
# pytest-xdist (pinned in requirements.lock). The workflow keeps PIP_LINE; slice 2 (B40) makes the next line PIP_LINE and
# empties PIP_LINE_NEXT. Any other install line stays red.
# B40 = slice 2 (Operator 13.12): the workflow installs pytest-xdist in both jobs (one install line, PIP_LINE above);
# PIP_LINE_NEXT is empty -- the old line without xdist and every other line are red again.
PIP_LINE_NEXT = ()


def _env_rules(text: str) -> list:
    probs = []
    for ln in text.splitlines():
        s = ln.split("#", 1)[0] if not ln.lstrip().startswith("run:") else ln
        if not s.strip() or ln.lstrip().startswith("#"):
            continue
        top = re.match(r"^([A-Za-z_][\w-]*)\s*:", ln)
        if top and top.group(1) not in TOP_KEYS_OK:
            probs.append(f"top-level key '{top.group(1)}:' not allowed (defaults / env / ... change every job)")
        if _ENV_FILE_RE.search(s):
            probs.append(f"writes the runner environment file ({_ENV_FILE_RE.search(s).group(0)}): {s.strip()[:80]}")
        m = _ENV_VAR_RE.search(s)
        if m and m.group(1) != "PIP_DISABLE_PIP_VERSION_CHECK":
            probs.append(f"sets / names {m.group(1)} (changes pytest / python / pip of later steps): {s.strip()[:80]}")
        if _PIP_RE.search(s) and s.strip() != PIP_LINE and s.strip() not in PIP_LINE_NEXT:
            probs.append(f"package install line differs from the pinned set: {s.strip()[:80]}")
    conc = []
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        if ln.startswith("concurrency:"):
            for x in lines[i + 1:]:
                if x and not x.startswith((" ", "#")):
                    break
                if x.strip() and not x.strip().startswith("#"):
                    conc.append(x.strip())
    if conc and tuple(conc) != CONCURRENCY_OK:
        probs.append(f"concurrency changed: {conc}")
    return probs


def _rules(text: str) -> list:
    jobs, probs = parse_steps(text)
    probs = list(probs) + _env_rules(text)
    if "continue-on-error" in text:
        probs.append("continue-on-error in the workflow")
    for job, steps in jobs.items():
        first_pt, upload = None, None
        for k, st in enumerate(steps):
            name = st["name"] or f"step@{st['line']}"
            if st["uses"] and not _SHA40.match(st["uses"]):
                probs.append(f"{job}/{name}: uses '{st['uses']}' not pinned to a full commit SHA")
            run = st["run"]
            code = _code_lines(run)
            is_pt = any(_PYTEST_RE.search(ln) for ln in code)
            if is_pt:
                probs += [f"{job}/{p}" for p in _pytest_step_problems(st)]
                if first_pt is None:
                    first_pt = k
            for rx, what in _SWALLOW:
                for ln in code:
                    if rx.search(ln):
                        if what == "set +e":
                            m = [re.match(r"^(\w+)=\$\?$", x) for x in code]
                            var = next((x.group(1) for x in m if x), None)
                            if var and code[-1] == f"exit ${var}":
                                continue
                        probs.append(f"{job}/{name}: swallows the exit code ({what}): {ln[:80]}")
            if st["name"] == UPLOAD_STEP:
                upload = k
        if first_pt is not None:
            if upload is None or upload < first_pt:
                probs.append(f"{job}: pytest step without a later '{UPLOAD_STEP}' step")
            else:
                for st in steps[first_pt + 1:upload]:
                    name = st["name"] or f"step@{st['line']}"
                    if st["uses"]:
                        probs.append(f"{job}/{name}: action step between pytest and '{UPLOAD_STEP}'")
                    for ln in _code_lines(st["run"]):
                        if ".xml" in ln.lower() and _XML_WRITE.search(ln):
                            probs.append(f"{job}/{name}: writes a *.xml before '{UPLOAD_STEP}': {ln[:80]}")
    return probs


def check_all(files: dict, baseline_text) -> list:
    """files: {path: bytes} of .github/workflows/*. -> all problems (baseline + semantics + pinned structure)."""
    probs = check_baseline(files, baseline_text)
    for p, b in sorted(files.items()):
        try:
            t = b.decode("utf-8-sig")
        except UnicodeDecodeError:
            probs.append(f"{p}: not UTF-8")
            continue
        probs += [f"{p}: {x}" for x in _rules(t)]
        if p in PINS:
            probs += [f"{p}: {x}" for x in check_structure(t, PINS[p])]
        else:
            probs.append(f"{p}: no structure pin in src/workflow_guard.py (a new workflow file)")
    return probs


def render_baseline(files: dict) -> str:
    head = ("# sha256 of every CI workflow file (src/workflow_guard.py, B34 A4; guarded zone). A change of a workflow needs\n"
            "# a new line here AND signed consent lines for both files.\n")
    return head + "".join(f"{sha256(b)} {p}\n" for p, b in sorted(files.items()))


def workflow_files(blobs: dict, read_bytes) -> dict:
    """{path: bytes} of .github/workflows/* from {path: blob} and read_bytes(blob)."""
    return {p: read_bytes(b) for p, b in blobs.items() if p.startswith(WF_PREFIX)}


def names(problems: Iterable[str]) -> list:
    return sorted(set(problems))


# ================================================================== B34 attempt 2 (review M1): structure + step pins
# A second, NON-allowable lock in a guarded Python file next to the sha256 baseline: the workflow is parsed (subset of
# YAML: mappings, lists of mappings, block scalars, flow lists) and compared with the expected structure -- triggers,
# permissions, the three jobs and their keys / env, the ordered step list of each job with (name or action, if, shell)
# and the sha256 of the run text of every critical step (pytest, guards, smokes, checks, control map). Any other `if:`
# than the pinned one, a new / removed / reordered step, a PYTEST_* or other env, continue-on-error, a changed trigger
# or a changed critical command -> problem. A real change of the workflow therefore needs this file, the baseline and
# the workflow itself changed together (all guarded, all signed).
EXPECTED_ON = {"push": {"branches": ["ci/**"]}, "workflow_dispatch": None}
EXPECTED_PERMISSIONS = {"contents": "read"}
JOB_KEYS = {"name", "runs-on", "timeout-minutes", "env", "steps", "needs", "if"}
STEP_KEYS = {"name", "uses", "with", "if", "shell", "run"}
ENV_OK = {"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "QT_QPA_PLATFORM": "offscreen", "PIP_DISABLE_PIP_VERSION_CHECK": "1"}
CRITICAL_STEPS = ("pytest src", "pytest root and tools", "test weakening guard (published base)",
                  "test weakening guard (code of the published base)", "guard mutation smoke (red zone)",
                  "implementation mutation smoke (red zone)", "xfail ids = known list", "skipped tests = known list",
                  "control map (this platform)", "control map (both platforms) + map freshness")


def _strip_comment(v: str) -> str:
    out, q = [], None
    for i, c in enumerate(v):
        if q:
            if c == q:
                q = None
        elif c in "'\"":
            q = c
        elif c == "#" and (i == 0 or v[i - 1] == " "):
            break
        out.append(c)
    return "".join(out).strip()


def _scalar(v: str):
    v = _strip_comment(v)
    if v == "":
        return None
    if v.startswith("[") and v.endswith("]"):
        return [_scalar(x.strip()) for x in v[1:-1].split(",") if x.strip()]
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
        return v[1:-1]
    return v


class _P:
    def __init__(self, text: str):
        self.lines = [ln.rstrip("\r") for ln in text.replace("\r\n", "\n").split("\n")]
        self.i = 0

    def _skip(self):
        while self.i < len(self.lines) and (not self.lines[self.i].strip() or self.lines[self.i].lstrip().startswith("#")):
            self.i += 1

    def block(self, ind: int):
        self._skip()
        if self.i >= len(self.lines):
            return None
        ln = self.lines[self.i]
        cur = len(ln) - len(ln.lstrip(" "))
        if cur < ind:
            return None
        if ln.lstrip().startswith("- "):
            return self.seq(cur)
        return self.map(cur)

    def seq(self, ind: int):
        out = []
        while True:
            self._skip()
            if self.i >= len(self.lines):
                return out
            ln = self.lines[self.i]
            cur = len(ln) - len(ln.lstrip(" "))
            if cur != ind or not ln.lstrip().startswith("- "):
                if cur > ind:
                    raise ValueError(f"line {self.i + 1}: unexpected indent in a list")
                return out
            self.lines[self.i] = " " * (ind + 2) + ln.lstrip()[2:]
            out.append(self.map(ind + 2))

    def map(self, ind: int):
        out = {}
        while True:
            self._skip()
            if self.i >= len(self.lines):
                return out
            ln = self.lines[self.i]
            cur = len(ln) - len(ln.lstrip(" "))
            if cur < ind:
                return out
            if cur > ind:
                raise ValueError(f"line {self.i + 1}: unexpected indent")
            s = ln.strip()
            if s.startswith("- ") or ":" not in s:
                raise ValueError(f"line {self.i + 1}: not a key")
            k, _, v = s.partition(":")
            k = k.strip()
            if k in out:
                raise ValueError(f"line {self.i + 1}: duplicate key {k}")
            v = v.strip()
            self.i += 1
            if v in ("|", "|-", ">", ">-"):
                body = []
                while self.i < len(self.lines):
                    t = self.lines[self.i]
                    if t.strip() and len(t) - len(t.lstrip(" ")) <= cur:
                        break
                    body.append(t)
                    self.i += 1
                while body and not body[-1].strip():
                    body.pop()
                bi = min((len(t) - len(t.lstrip(" ")) for t in body if t.strip()), default=0)
                out[k] = "\n".join(t[bi:] for t in body)
            elif _strip_comment(v) == "":
                out[k] = self.block(cur + 1)
            else:
                out[k] = _scalar(v)


def parse_yaml_subset(text: str):
    p = _P(text)
    top = p.map(0)
    p._skip()
    if p.i < len(p.lines):
        raise ValueError(f"line {p.i + 1}: not parsed")
    return top


def run_sha(run) -> str:
    return sha256("\n".join(x.rstrip() for x in str(run or "").split("\n")).strip().encode("utf-8"))


def skeleton(text: str) -> dict:
    """{job: [(id, if, shell, run_sha or '')]} + top keys -- what the pins below are made of."""
    y = parse_yaml_subset(text)
    out = {"on": y.get("on"), "permissions": y.get("permissions"), "jobs": {}}
    for j, body in (y.get("jobs") or {}).items():
        steps = []
        for st in (body or {}).get("steps") or []:
            sid = st.get("name") or ("uses:" + str(st.get("uses", "")).split("@")[0])
            steps.append([sid, st.get("if"), st.get("shell"), run_sha(st.get("run")) if sid in CRITICAL_STEPS else "",
                          json.dumps(st.get("with"), sort_keys=True), str(st.get("uses", ""))])
        out["jobs"][j] = {"keys": sorted(body or {}), "if": (body or {}).get("if"),
                          "timeout": (body or {}).get("timeout-minutes"), "needs": (body or {}).get("needs"),
                          "env": (body or {}).get("env"), "steps": steps}
    return out


def check_structure(text: str, pins: dict) -> list:
    try:
        sk = skeleton(text)
        y = parse_yaml_subset(text)
    except ValueError as e:
        return [f"workflow does not parse as the expected YAML subset: {e}"]
    probs = []
    if sk["on"] != EXPECTED_ON:
        probs.append(f"triggers changed: {sk['on']}")
    if sk["permissions"] != EXPECTED_PERMISSIONS:
        probs.append(f"permissions changed: {sk['permissions']}")
    if set(sk["jobs"]) != set(pins["jobs"]):
        probs.append(f"jobs changed: {sorted(sk['jobs'])}")
    for j, want in pins["jobs"].items():
        got = sk["jobs"].get(j)
        if got is None:
            continue
        if set(got["keys"]) - JOB_KEYS:
            probs.append(f"{j}: job keys {sorted(set(got['keys']) - JOB_KEYS)} not allowed")
        for k in ("if", "timeout", "needs", "env"):
            if got[k] != want[k] and not (k == "timeout" and got[k] in TIMEOUT_NEXT.get(j, ())):
                probs.append(f"{j}: job {k} changed: {got[k]!r}")
        if got["env"] and any(ENV_OK.get(k) != v for k, v in got["env"].items()):
            probs.append(f"{j}: env other than {sorted(ENV_OK)}")
        if [s[:3] for s in got["steps"]] != [s[:3] for s in want["steps"]]:
            probs.append(f"{j}: step list / if / shell changed: {[s[:3] for s in got['steps']]}")
        elif [s[4:] for s in got["steps"]] != [s[4:] for s in want["steps"]]:
            probs.append(f"{j}: with: / uses: of a step changed")
        else:
            for a, b in zip(got["steps"], want["steps"]):
                if a[3] != b[3] and a[3] not in RUN_SHA_NEXT.get((j, a[0]), ()):
                    probs.append(f"{j}/{a[0]}: run text of a critical step changed")
        for st in (y["jobs"][j] or {}).get("steps") or []:
            if set(st) - STEP_KEYS:
                probs.append(f"{j}/{st.get('name') or st.get('uses')}: step keys {sorted(set(st) - STEP_KEYS)} not allowed")
    return probs


def render_pins(text: str) -> dict:
    sk = skeleton(text)
    return {"jobs": {j: {k: v for k, v in b.items() if k != "keys"} for j, b in sk["jobs"].items()}}


# generated from the B34 workflow by render_pins (tools: python -c ... render_pins); changes only together with the workflow
# B36 K-1 (fix1, двухсрезный ввод якоря ключа): шаг CI «code of the published base» проверяет workflow PINS
# ОПУБЛИКОВАННОЙ базы, и такая проблема строкой согласия не снимается. Срез 1 (B36, b9f8fe6) workflow не менял и заранее
# разрешал ровно один следующий текст шага сторожа (RUN_SHA_NEXT). B37 = срез 2: этот текст -- с
# `--key-anchor "${{ vars.CONSENT_KEY_FP }}"` -- внесён в workflow + baseline, его хэш перенесён в PINS, RUN_SHA_NEXT пуст:
# шаг сторожа без якоря снова красный; пустая переменная репозитория даёт `--key-anchor ""` -> anchor_empty -> красный.
# B39 (audit B37/B38 look-ahead, Operator Q2=[1] 12.12): Windows split, slice 1. pytest-windows 32:55 of 45 on a003faf;
# the suite passes with 2 xdist workers (EXEC cloud 12.12: 8685 passed / 35 skipped / 21 xfailed, same as serial).
# The workflow keeps the serial run (pytest-xdist is only installed, pinned in requirements.lock); exactly ONE next
# text of the critical step "pytest src" of pytest-windows is pre-accepted: the same command with `-n 2`. Slice 2 (B40)
# puts it into the workflow + baseline + PINS and empties RUN_SHA_NEXT. Every other text (-n 4, -n auto, linux) is red.
# B40 = slice 2: pytest-windows / pytest src runs with `-n 2` (workflow + baseline + PINS); RUN_SHA_NEXT is empty --
# the serial text and every other text are red again. pytest-linux stays serial.
RUN_SHA_NEXT = {}
# B36 CI-1 (audit B35; same two-slice way as K-1). Slice 1 (B36) pre-accepted only pytest-windows 45; B37 = slice 2:
# the workflow is at 45, 45 is in PINS, TIMEOUT_NEXT is empty (30 and every other value are red again). The next change
# of a job timeout needs a new slice 1 (a value in TIMEOUT_NEXT published first).
# B38 CI-1L slice 1 (audit B37 look-ahead: pytest-linux 24:51 of 30 on a78ba8f) pre-accepted pytest-linux 45.
# B39 = slice 2: the workflow runs pytest-linux at 45, 45 is in PINS, TIMEOUT_NEXT is empty again (30 and every other
# value red). The next change of a job timeout needs a new slice 1.
TIMEOUT_NEXT = {}
PINS = {'.github/workflows/pytest.yml': {'jobs': {'control-map': {'env': {'PYTHONIOENCODING': 'utf-8', 'PYTHONUTF8': '1'},
                                                           'if': 'always()',
                                                           'needs': ['pytest-windows', 'pytest-linux'],
                                                           'steps': [['uses:actions/checkout',
                                                                      None,
                                                                      None,
                                                                      '',
                                                                      '{"fetch-depth": "0", "persist-credentials": '
                                                                      '"false"}',
                                                                      'actions/checkout@d23441a48e516b6c34aea4fa41551a30e30af803'],
                                                                     ['uses:actions/setup-python',
                                                                      None,
                                                                      None,
                                                                      '',
                                                                      '{"python-version": "3.12"}',
                                                                      'actions/setup-python@ece7cb06caefa5fff74198d8649806c4678c61a1'],
                                                                     ['uses:actions/download-artifact',
                                                                      None,
                                                                      None,
                                                                      '',
                                                                      '{"name": "pytest-reports-windows", "path": '
                                                                      '"reports/windows"}',
                                                                      'actions/download-artifact@37930b1c2abaa49bbe596cd826c3c89aef350131'],
                                                                     ['uses:actions/download-artifact',
                                                                      None,
                                                                      None,
                                                                      '',
                                                                      '{"name": "pytest-reports-linux", "path": '
                                                                      '"reports/linux"}',
                                                                      'actions/download-artifact@37930b1c2abaa49bbe596cd826c3c89aef350131'],
                                                                     ['control map (both platforms) + map freshness',
                                                                      None,
                                                                      'bash',
                                                                      '4b25245560476491171ed76a31e7a3aaa6da8ff5348d0fa4befd6d4aed325ca2',
                                                                      'null',
                                                                      ''],
                                                                     ['Upload control map reports',
                                                                      'always()',
                                                                      None,
                                                                      '',
                                                                      '{"if-no-files-found": "warn", "name": '
                                                                      '"control-map", "path": '
                                                                      '"control_map_verify.txt\\ncontrol_map_fresh.md", '
                                                                      '"retention-days": "7"}',
                                                                      'actions/upload-artifact@b7c566a772e6b6bfb58ed0dc250532a479d7789f']],
                                                           'timeout': '10'},
                                           'pytest-linux': {'env': {'PIP_DISABLE_PIP_VERSION_CHECK': '1',
                                                                    'PYTHONIOENCODING': 'utf-8',
                                                                    'PYTHONUTF8': '1',
                                                                    'QT_QPA_PLATFORM': 'offscreen'},
                                                            'if': None,
                                                            'needs': None,
                                                            'steps': [['uses:actions/checkout',
                                                                       None,
                                                                       None,
                                                                       '',
                                                                       '{"fetch-depth": "0", "persist-credentials": '
                                                                       '"false"}',
                                                                       'actions/checkout@d23441a48e516b6c34aea4fa41551a30e30af803'],
                                                                      ['uses:actions/setup-python',
                                                                       None,
                                                                       None,
                                                                       '',
                                                                       '{"cache": "pip", "cache-dependency-path": '
                                                                       '"requirements.txt\\nrequirements.lock", '
                                                                       '"python-version": "3.12"}',
                                                                       'actions/setup-python@ece7cb06caefa5fff74198d8649806c4678c61a1'],
                                                                      ['System libraries (Qt runtime)',
                                                                       None,
                                                                       'bash',
                                                                       '',
                                                                       'null',
                                                                       ''],
                                                                      ['Install dependencies (versions pinned by '
                                                                       'requirements.lock)',
                                                                       None,
                                                                       'pwsh',
                                                                       '',
                                                                       'null',
                                                                       ''],
                                                                      ['test weakening guard (published base)',
                                                                       'always()',
                                                                       'bash',
                                                                       'da796e26b6e38ebd6239ee96d6110e9119d0f568a204fb03c75829db8edb62be',
                                                                       'null',
                                                                       ''],
                                                                      ['test weakening guard (code of the published '
                                                                       'base)',
                                                                       'always()',
                                                                       'python',
                                                                       '1d7ab734ce96b1d6a89490b925d9026c46289f63a57ab3939099ee9deab98f64',
                                                                       'null',
                                                                       ''],
                                                                      ['guard mutation smoke (red zone)',
                                                                       'always()',
                                                                       'bash',
                                                                       '9f40711684889c08270612a7d74feca459280b520d0a8da2090dc0f9f2b2cf74',
                                                                       'null',
                                                                       ''],
                                                                      ['implementation mutation smoke (red zone)',
                                                                       'always()',
                                                                       'bash',
                                                                       '48f2713fbdef1b07bb8e90947a17dae7b8fad0b4a8cd5d930157b41a28a51f87',
                                                                       'null',
                                                                       ''],
                                                                      ['pytest src',
                                                                       None,
                                                                       'bash',
                                                                       '1b0daa3be07d69185e56b79d1db616d407fd36f62425e7a746d7490f03fbc256',
                                                                       'null',
                                                                       ''],
                                                                      ['pytest root and tools',
                                                                       'always()',
                                                                       'bash',
                                                                       'dfe894f8284d46355211aeab1ede661626ee38dbac5be6052fb1fd48516d8a3b',
                                                                       'null',
                                                                       ''],
                                                                      ['xfail ids = known list',
                                                                       'always()',
                                                                       'pwsh',
                                                                       '246f41d3777856b9d8252fbdcc8dcfa7edfb40a33d3917658e0dd4132e3a5b95',
                                                                       'null',
                                                                       ''],
                                                                      ['skipped tests = known list',
                                                                       'always()',
                                                                       'pwsh',
                                                                       'cb8cba857b9bc5a10052346259bb39becbf4e0fa116597660077e59ca5656efb',
                                                                       'null',
                                                                       ''],
                                                                      ['control map (this platform)',
                                                                       'always()',
                                                                       'bash',
                                                                       'e88c23e712a2bbf59ccb9849f3e4cb250a492022ee7feda3ba6c7bae23053d17',
                                                                       'null',
                                                                       ''],
                                                                      ['Upload test reports',
                                                                       'always()',
                                                                       None,
                                                                       '',
                                                                       '{"if-no-files-found": "warn", "name": '
                                                                       '"pytest-reports-linux", "path": '
                                                                       '"pytest_src.txt\\npytest_src.xml\\npytest_extra.txt\\npytest_extra.xml", '
                                                                       '"retention-days": "7"}',
                                                                       'actions/upload-artifact@b7c566a772e6b6bfb58ed0dc250532a479d7789f']],
                                                            'timeout': '45'},
                                           'pytest-windows': {'env': {'PIP_DISABLE_PIP_VERSION_CHECK': '1',
                                                                      'PYTHONIOENCODING': 'utf-8',
                                                                      'PYTHONUTF8': '1',
                                                                      'QT_QPA_PLATFORM': 'offscreen'},
                                                              'if': None,
                                                              'needs': None,
                                                              'steps': [['uses:actions/checkout',
                                                                         None,
                                                                         None,
                                                                         '',
                                                                         '{"fetch-depth": "0", '
                                                                         '"persist-credentials": "false"}',
                                                                         'actions/checkout@d23441a48e516b6c34aea4fa41551a30e30af803'],
                                                                        ['uses:actions/setup-python',
                                                                         None,
                                                                         None,
                                                                         '',
                                                                         '{"cache": "pip", "cache-dependency-path": '
                                                                         '"requirements.txt\\nrequirements.lock", '
                                                                         '"python-version": "3.12"}',
                                                                         'actions/setup-python@ece7cb06caefa5fff74198d8649806c4678c61a1'],
                                                                        ['Install dependencies (versions pinned by '
                                                                         'requirements.lock)',
                                                                         None,
                                                                         'pwsh',
                                                                         '',
                                                                         'null',
                                                                         ''],
                                                                        ['test weakening guard (published base)',
                                                                         'always()',
                                                                         'cmd',
                                                                         'da796e26b6e38ebd6239ee96d6110e9119d0f568a204fb03c75829db8edb62be',
                                                                         'null',
                                                                         ''],
                                                                        ['test weakening guard (code of the '
                                                                         'published base)',
                                                                         'always()',
                                                                         'python',
                                                                         '1d7ab734ce96b1d6a89490b925d9026c46289f63a57ab3939099ee9deab98f64',
                                                                         'null',
                                                                         ''],
                                                                        ['guard mutation smoke (red zone)',
                                                                         'always()',
                                                                         'cmd',
                                                                         '9f40711684889c08270612a7d74feca459280b520d0a8da2090dc0f9f2b2cf74',
                                                                         'null',
                                                                         ''],
                                                                        ['implementation mutation smoke (red zone)',
                                                                         'always()',
                                                                         'cmd',
                                                                         '48f2713fbdef1b07bb8e90947a17dae7b8fad0b4a8cd5d930157b41a28a51f87',
                                                                         'null',
                                                                         ''],
                                                                        ['pytest src',
                                                                         None,
                                                                         'cmd',
                                                                         '32c3f92b1e2558b416e36114d0068c3d01193f52f34314ff5f1d5e8eef8d68b8',
                                                                         'null',
                                                                         ''],
                                                                        ['pytest root and tools',
                                                                         'always()',
                                                                         'cmd',
                                                                         'a30d9543f0b2a251005f7140c706d552502ab5929e32106fccd86dbd3cd29081',
                                                                         'null',
                                                                         ''],
                                                                        ['xfail ids = known list',
                                                                         'always()',
                                                                         'pwsh',
                                                                         '246f41d3777856b9d8252fbdcc8dcfa7edfb40a33d3917658e0dd4132e3a5b95',
                                                                         'null',
                                                                         ''],
                                                                        ['skipped tests = known list',
                                                                         'always()',
                                                                         'pwsh',
                                                                         'ef6ccdcb4003494ea738eb9c5be8b9266b445b335704d5b23302ae2985e4d10a',
                                                                         'null',
                                                                         ''],
                                                                        ['control map (this platform)',
                                                                         'always()',
                                                                         'cmd',
                                                                         '32ebcab5ab8a00f9c11ea052924ec1f82c22274b400506ac5868e511958e04a3',
                                                                         'null',
                                                                         ''],
                                                                        ['Upload test reports',
                                                                         'always()',
                                                                         None,
                                                                         '',
                                                                         '{"if-no-files-found": "warn", "name": '
                                                                         '"pytest-reports-windows", "path": '
                                                                         '"pytest_src.txt\\npytest_src.xml\\npytest_extra.txt\\npytest_extra.xml", '
                                                                         '"retention-days": "7"}',
                                                                         'actions/upload-artifact@b7c566a772e6b6bfb58ed0dc250532a479d7789f']],
                                                              'timeout': '45'}}}}
