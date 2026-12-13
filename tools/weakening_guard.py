"""CLI сторожа ослабления тестов (src/weakening_guard.py): база против снимка, по git (в CI база -- опубликованный коммит).

  python tools/weakening_guard.py [--repo .] [--base auto|<ревизия>] [--head HEAD] [--collect]
      [--allow .github/test_weakening_allow.txt] [--guarded-allow .github/guarded_change_allow.txt]
  (--base по умолчанию HEAD~1 -- только для ручного прогона; CI и run блока -- --base auto / явная база)

Читает файлы обеих ревизий (коммит или дерево) из git (git ls-tree / cat-file), не из рабочего дерева: тестовые --
для ослаблений, все -- для охраняемой зоны (B33 H2.2 / H2.3); оба списка разрешений -- из ревизии head (нет файла --
пустой список; повтор ключа или entry_sha16 между файлами -- ошибка). B33 H2.5: в CI этот файл и src/weakening_guard.py
берутся из БАЗОВОЙ ревизии (git show <база>:...), правка сторожа действует со следующего блока. Печатает по строке на
находку (`WEAKENING red <ключ>` / `WEAKENING allowed <ключ>`), неиспользованные разрешения (`WEAKENING unused <ключ>`)
и итог `WEAKENING_SUMMARY base=<tree sha12> head=<tree sha12> test_files=<n>/<n> findings=<n> red=<n> allowed=<n>
guarded=<n>` (guarded -- находки охраняемой зоны, они входят в findings).
B33 v2 C3 (B32m D1): --base auto -- база = git merge-base <head> refs/remotes/origin/oko-live (последний
опубликованный коммит, в CI -- checkout с fetch-depth 0); базу определить нельзя -- код 2 (красный), молчаливого
HEAD~1 нет. B33 v2 C4 (B32m D2): --collect -- обе ревизии экспортируются (git archive) во временную папку и
собираются `python -m pytest --collect-only -q src`; исчезнувший node ID (в т.ч. вариант parametrize) --
removed_test; сбой сборки любой стороны -- код 2.
Код возврата: 0 -- ослаблений без разрешения нет; 1 -- есть (красный); 2 -- ошибка (нет базы: в CI checkout
с fetch-depth 0 и origin/oko-live; сбой --collect; плохой список разрешений) -- тоже красный.
B34: the guarded zone also covers the BODIES of the map tests (map_test_body_changed, early_exit; src/map_body_guard.py);
every allow line of the delta needs an Ed25519 signature checked with the key of the base (`WEAKENING red consent_sig:...`,
summary `CONSENT_SIG delta_lines=<n> bad=<n> key=base|snapshot_bootstrap`; src/consent_sig.py); the whole workflow is
pinned by .github/workflow_baseline.txt and checked semantically (`WEAKENING red workflow:...`, `WORKFLOW_GUARD
problems=<n>`; src/workflow_guard.py). Neither kind can be allowed by a line; both count into red."""
import argparse
import io
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import weakening_guard as wg  # noqa: E402
import consent_sig as sg  # noqa: E402  (B34 A2)
import workflow_guard as wfg  # noqa: E402  (B34 A4)


_CHILD_DROP = ("PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP", "PYTHONUSERBASE", "PYTHONSAFEPATH", "PYTHONWARNINGS",
               "PYTHONINSPECT", "PYTHONEXECUTABLE", "PYTHONNOUSERSITE", "PYTEST_ADDOPTS", "PYTEST_CURRENT_TEST",
               "PYTEST_PLUGINS", "PYTEST_DISABLE_PLUGIN_AUTOLOAD", "PYTEST_DEBUG", "OKO_NOTIFY_OFF", "OKO_SIGMA_LIVE",
               "OKO_REQUEST_TS", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
               "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE", "GIT_CONFIG_PARAMETERS",
               "GIT_CONFIG_COUNT", "GIT_CEILING_DIRECTORIES")


def child_env() -> dict:
    """B33 attempt 4 (item 3): hermetic environment of a child (git / pytest): without the parent variables that change
    Python / pytest / git (PYTHONHOME, PYTHONPATH, PYTEST_ADDOPTS -q would empty --collect-only, OKO_B33_*, GIT_DIR ...),
    with UTF-8 stdio."""
    env = {k: v for k, v in os.environ.items() if k.upper() not in _CHILD_DROP
           and not k.upper().startswith(("OKO_B33_", "GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"))}
    env.update(PYTHONIOENCODING="utf-8", PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    return env


def _git(repo: Path, *args: str) -> bytes:
    r = subprocess.run(["git", "-C", str(repo), "-c", "core.quotepath=false", *args], capture_output=True, env=child_env())
    if r.returncode != 0:
        raise RuntimeError(f"git {args[0]} rc={r.returncode}")
    return r.stdout


def all_blobs(repo: Path, rev: str) -> dict:
    """{путь: blob} всех файлов ревизии."""
    out = {}
    for ln in _git(repo, "ls-tree", "-r", "-z", rev).split(b"\0"):
        if not ln:
            continue
        meta, path = ln.split(b"\t", 1)
        mode, typ, blob = meta.decode("ascii").split()
        if typ == "blob":
            out[path.decode("utf-8")] = blob
    return out


def read_blob(repo: Path, blob: str) -> str:
    return _git(repo, "cat-file", "blob", blob).decode("utf-8-sig", errors="replace")


def test_files(repo: Path, rev: str, blobs: dict = None) -> dict:
    """{путь: (blob, исходник)} тестовых файлов ревизии."""
    blobs = all_blobs(repo, rev) if blobs is None else blobs
    return {p: (b, read_blob(repo, b)) for p, b in blobs.items() if wg.is_test_path(p)}


PUBLISHED = "refs/remotes/origin/oko-live"
LEGACY_ALLOW = (".github/test_weakening_allow.txt", ".github/guarded_change_allow.txt")
# B34: the code of the guard (the CI step "code of the published base" copies exactly these files of the base that exist)
GUARD_CODE = ("src/weakening_guard.py", "tools/weakening_guard.py", "src/map_body_guard.py", "src/consent_sig.py",
              "src/workflow_guard.py")


def resolve_auto(repo: Path, head: str = "HEAD") -> str:
    """B33 v2 C3: база = merge-base(head, опубликованная ветка); нельзя определить -> ''."""
    try:
        return _git(repo, "merge-base", head, PUBLISHED).decode("ascii", "replace").strip()
    except RuntimeError:
        return ""


def collect_ids(repo: Path, rev: str) -> list:
    """Собранные node ID ревизии: git archive -> временная папка -> pytest --collect-only -q src. Сбой -> RuntimeError."""
    with tempfile.TemporaryDirectory(prefix="wg_collect_") as td:
        with tarfile.open(fileobj=io.BytesIO(_git(repo, "archive", "--format=tar", rev))) as tf:
            tf.extractall(td)
        r = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "src"],
                           cwd=td, capture_output=True, timeout=900, env=child_env())
        if r.returncode not in (0, 5):
            raise RuntimeError(f"collect rc={r.returncode}")
        ids = [ln.strip() for ln in r.stdout.decode("utf-8", "replace").splitlines() if "::" in ln and not ln.startswith(" ")]
        if not ids and any(Path(td, "src").glob("test_*.py")):     # B33 attempt 4: 0 node IDs with test files = broken collect, not "nothing removed"
            raise RuntimeError("collect gave 0 node IDs although src/test_*.py exist")
        return ids


def read_allow(repo: Path, tree: str, rels: list) -> tuple:
    """Оба списка разрешений из ревизии tree -> (allow, ошибки). Нет файла -- пусто."""
    allow, errs, seen16 = {}, [], {}
    for rel in rels:
        try:
            lines = _git(repo, "show", f"{tree}:{rel}").decode("utf-8-sig").splitlines()
        except RuntimeError:
            lines = []
        a, e = wg.parse_allow(lines)
        errs += [f"{rel}: {x}" for x in e]
        for k, v in a.items():
            if k in allow:
                errs.append(f"{rel}: key {k} already in {seen16.get(allow[k][3], '?')}")
            elif v[3] in seen16:
                errs.append(f"{rel}: entry_sha16 {v[3]} already in {seen16[v[3]]}")
            else:
                allow[k] = v
                seen16[v[3]] = rel
    return allow, errs


def read_text_at(repo: Path, tree: str, rel: str):
    """Text of rel in the revision, None when absent."""
    try:
        return _git(repo, "show", f"{tree}:{rel}").decode("utf-8-sig")
    except RuntimeError:
        return None


def signature_problems(repo: Path, b: str, h: str, hall: dict, now=None) -> tuple:
    """B34 A2 (attempt 2): the lines of .github/consent_allow.txt NEW in head (not byte-equal to a base line) need a
    seal of .github/consent_sig.txt checked with the public key of BASE over the version of the key's file in head;
    TTL from the signed issued_at against the clock of this checker (never a git date). Bootstrap: base without a key
    -> the key of head, reported. -> (usable delta lines, base lines, [(key, why)], checked, key_source)."""
    ba, _ = read_allow(repo, b, [sg.ALLOW_FILE])
    ha, herrs = read_allow(repo, h, [sg.ALLOW_FILE])
    delta = sg.delta_lines(ba, ha)
    pub_text = read_text_at(repo, b, sg.PUB_FILE)
    src = "base"
    if pub_text is None:
        pub_text, src = read_text_at(repo, h, sg.PUB_FILE), "snapshot_bootstrap"
    pub, perr = sg.parse_pub((pub_text or "").splitlines()) if pub_text is not None else (None, ["no key"])
    sigs, serr = sg.parse_sigs((read_text_at(repo, h, sg.SIG_FILE) or "").splitlines())
    bl, berr = sg.parse_ledger((read_text_at(repo, b, sg.LEDGER_FILE) or "").splitlines())
    hl, herr = sg.parse_ledger((read_text_at(repo, h, sg.LEDGER_FILE) or "").splitlines())
    bad = [(sg.PUB_FILE, "key_error:" + e) for e in perr if delta] + [(sg.SIG_FILE, "format:" + e) for e in serr]
    bad += [(sg.LEDGER_FILE, "format:" + e) for e in herr] + [(sg.ALLOW_FILE, "format:" + e) for e in herrs]
    versions = {p: blob[:32] for p, blob in hall.items()}
    bad += sg.check_delta(ba, ha, sigs, pub, bl, hl, now, versions)
    badk = {k for k, _ in bad}
    usable = {k: v for k, v in delta.items() if k not in badk}
    return usable, ba, bad, len(delta), src


def anchor_problems(repo: Path, b: str, h: str, anchor) -> list:
    """B36 K-1: the key that checks the seals (base key; bootstrap: snapshot key) AND the key of the snapshot must have
    the fingerprint of the anchor kept OUTSIDE the snapshot (CI: repository variable CONSENT_KEY_FP). -> [problem]."""
    keys = {}
    for label, rev in (("base_key", b), ("head_key", h)):
        txt = read_text_at(repo, rev, sg.PUB_FILE)
        if txt is None and label == "base_key":
            continue                                      # bootstrap: no base key -> the head key checks (anchored)
        keys[label] = sg.parse_pub(txt.splitlines())[0] if txt is not None else None
    return sg.anchor_problems(anchor, keys)


def workflow_problems(repo: Path, h: str, hall: dict) -> list:
    """B34 A4: whole-workflow sha256 baseline + semantic checks of the head revision."""
    files = wfg.workflow_files(hall, lambda blob: _git(repo, "cat-file", "blob", blob))
    return wfg.check_all(files, read_text_at(repo, h, wfg.BASELINE))


def _utf8_stdio() -> None:
    """B33 v2 попытка 3: вывод CLI всегда UTF-8. Под `python -I` (PYTHONIOENCODING игнорируется) на Windows консоль
    и канал -- cp1251 / cp866; скрипты блока и тесты читают вывод как UTF-8 (иначе UnicodeDecodeError)."""
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def _say(s: str) -> None:
    """B33 attempt 4: CLI output is ASCII (non-ASCII data -> backslash escapes); UTF-8 stdio stays as the second line."""
    print(s.encode("ascii", "backslashreplace").decode("ascii"))


def main(argv=None) -> int:
    _utf8_stdio()
    ap = argparse.ArgumentParser(prog="weakening_guard")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--base", default="HEAD~1")
    ap.add_argument("--head", default="HEAD")
    ap.add_argument("--allow", default=".github/test_weakening_allow.txt")
    ap.add_argument("--guarded-allow", default=".github/guarded_change_allow.txt")
    ap.add_argument("--collect", action="store_true", help="B33 v2 C4: compare the collected node IDs (pytest --collect-only)")
    ap.add_argument("--now", default="", help="B34: checker clock YYYY-MM-DDTHH:MM:SSZ (tests only; CI uses its own clock)")
    ap.add_argument("--key-anchor", default=None, help="B36 K-1: sha256 hex of the consent public key, from OUTSIDE the "
                    "snapshot (CI: ${{ vars.CONSENT_KEY_FP }}); given but empty / other key -> red")
    a = ap.parse_args(argv)
    repo = Path(a.repo)
    if a.base == "auto":                                  # B33 v2 C3: база = опубликованный коммит
        a.base = resolve_auto(repo, a.head)
        if not a.base:
            _say(f"WEAKENING_ERROR base auto: merge-base {a.head} {PUBLISHED} not found (checkout fetch-depth 0 and the "
                  f"published branch are needed) -- red, no silent HEAD~1")
            return 2
        _say(f"WEAKENING_BASE auto = merge-base {a.head} oko-live = {a.base[:12]}")
    try:
        b = _git(repo, "rev-parse", "--verify", "-q", a.base + "^{tree}").decode("ascii", "replace").strip()
        h = _git(repo, "rev-parse", "--verify", "-q", a.head + "^{tree}").decode("ascii", "replace").strip()
    except RuntimeError:
        _say(f"WEAKENING_ERROR base or head not found ({a.base} / {a.head}): the base commit is needed "
              f"(actions/checkout fetch-depth: 0)")
        return 2
    if a.allow != LEGACY_ALLOW[0] or a.guarded_allow != LEGACY_ALLOW[1]:
        _say("WEAKENING_ERROR --allow / --guarded-allow name legacy files; B34 reads only " + sg.ALLOW_FILE)
        return 2
    _say(f"WEAKENING_LEGACY_ALLOW {LEGACY_ALLOW[0]} / {LEGACY_ALLOW[1]} ignored (read only by the ed10936 base step)")
    now = None
    if a.now:
        import datetime as dt
        now = dt.datetime.strptime(a.now, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    ball, hall = all_blobs(repo, b), all_blobs(repo, h)
    base, head = test_files(repo, b, ball), test_files(repo, h, hall)
    guarded = wg.compare_guarded(ball, hall, lambda blob: read_blob(repo, blob))
    found = sorted(set(wg.compare(base, head)) | set(guarded))
    if a.collect:                                         # B33 v2 C4: исчезнувшие собранные случаи
        try:
            cb, ch = collect_ids(repo, b), collect_ids(repo, h)
        except (RuntimeError, OSError, subprocess.SubprocessError, tarfile.TarError) as e:
            _say(f"WEAKENING_ERROR collect-only failed ({type(e).__name__}: {e}) -- red")
            return 2
        _say(f"WEAKENING_COLLECT base={len(cb)} head={len(ch)}")
        found = sorted(set(found) | set(wg.compare_cases(cb, ch)))
    _, herr = read_allow(repo, h, [sg.ALLOW_FILE])
    if herr:                                                  # a line that does not parse: error, as before B34
        for e in herr:
            _say(f"WEAKENING_ALLOW_ERROR {e}")
        return 2
    allow, base_allow, sig_bad, sig_n, sig_src = signature_problems(repo, b, h, hall, now)     # B34 A2
    j = wg.judge(found, allow)
    stale = [k for k in j["red"] if k in base_allow]           # B34 attempt 2 (F5): an old line allows nothing
    for k in stale:
        _say(f"WEAKENING red stale_allow:{k} (a line of the published snapshot; a finding needs a NEW sealed line)")
    for k, why in sig_bad:
        _say(f"WEAKENING red consent_sig:{k} {why}")
    _say(f"CONSENT_SIG delta_lines={sig_n} usable={len(allow)} bad={len(sig_bad)} key={sig_src}")
    if a.key_anchor is None:
        anc_bad = []
        # B39 LOW-4 (audits B37/B38): the old text claimed CI passes the anchor -- not true for the step with the code of
        # the published base; the anchor is checked in the step with the code of the snapshot.
        _say("CONSENT_KEY_ANCHOR not_requested (no --key-anchor in this run; in CI the anchor is checked in the step "
             "with the code of the snapshot, not in the step with the code of the published base)")
    else:
        anc_bad = anchor_problems(repo, b, h, a.key_anchor)                                  # B36 K-1
        for x in anc_bad:
            _say(f"WEAKENING red consent_key_anchor:{x}")
        _say(f"CONSENT_KEY_ANCHOR {'ok' if not anc_bad else 'red'} problems={len(anc_bad)}")
    wf_bad = workflow_problems(repo, h, hall)                                                 # B34 A4
    for x in wf_bad:
        _say(f"WEAKENING red workflow:{x}")
    _say(f"WORKFLOW_GUARD problems={len(wf_bad)}")
    for k in j["red"]:
        _say(f"WEAKENING red {k}")
    for k in j["allowed"]:
        _say(f"WEAKENING allowed {k} | {allow[k][0]} | {allow[k][1]} | {allow[k][2]} | {allow[k][3]}")
    for k in j["unused_allow"]:
        _say(f"WEAKENING unused {k}")
    red_n = len(j["red"]) + len(sig_bad) + len(wf_bad) + len(anc_bad)   # stale lines are already in j["red"]
    _say(f"WEAKENING_SUMMARY base={b[:12]} head={h[:12]} test_files={len(base)}/{len(head)} findings={len(found)} "
          f"red={red_n} allowed={len(j['allowed'])} guarded={len(guarded)}")
    return 0 if red_n == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
