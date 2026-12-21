"""B43 P-1i (audit B42, MEDIUM) + P-1i-p (RECON B43): a rival of the same account swapped an input of the run copy
WHILE the step ran and put the bytes back before after_step: the step worked on the swap, the receipt was GREEN, and
§4 promised RED. The same held for a package file of the copy (only chmod read-only, which the same account undoes).

Class (rule 25, P-1 family): the KPP may not promise more than it holds. Invariant: from a re-hash of the copy UNDER
the hold until after_step has checked it, every package file of the copy and every input of the card is open with
read sharing only (Windows: nobody can open it for writing, rename or delete it); a difference found by the re-hash ->
REFUSED pkg_changed, nothing runs. Honest limit (declared in §4): elsewhere than Windows the hold is a plain read
handle -- a swap that is put back before the end of the step is not seen there (liar i1_platform states both sides).
Liars: i1_order, i1_rehash, i1p_rehash, i1_added, i1_platform, i2_platform."""
from __future__ import annotations

import os
import stat
from pathlib import Path

import kpp
from test_b35_kpp import (  # noqa: F401 -- fixtures reused
    OWNER, _b36_talk_judge_passthrough, b35_no_machine_zone, card, env, make_block, press, write_request,
)
from test_b38_kpp_whitelist import Dropper, _pressed

SWAP = '{"target": "RIVAL"}'
CARD = '{"target": "card"}'


def _cfg(env, text=CARD):
    f = env.root / "b35" / "config.json"
    f.write_text(text, encoding="ascii")
    return f


def _k(env, launcher, copy_holder=None):
    return kpp.Kpp(root=env.root, db=env.db, journal_db=env.jdb, word_file=env.wf, launcher=launcher, clock=env.clock,
                   elevated=lambda: False, copy_holder=copy_holder)


class RecHold:
    """Records what the copy hold covers and when it is entered / left; `before` runs just before the hold is taken."""

    def __init__(self, before=None):
        self.before, self.paths, self.log = before, [], []

    def __call__(self, paths):
        self.paths = [Path(p) for p in paths]
        if self.before:
            self.before(self.paths)
        return self

    def __enter__(self):
        self.log.append("enter")
        return self

    def __exit__(self, *exc):
        run = self.paths[0].parent if self.paths else None
        self.log.append(("exit", bool(run and run.exists())))      # the copy must still be there when released
        return False


def _unlock(p: Path):
    try:
        os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass


def test_b43_p1i_liar_i1_order_the_step_runs_inside_the_copy_hold_of_package_and_inputs(env):
    _cfg(env)
    hold = RecHold()
    seen = []
    k = _k(env, Dropper(lambda s, c: seen.append(list(hold.log))), copy_holder=hold)
    r = k.launch(_pressed(env, k=k))
    assert r["result"] == "GREEN", r
    assert seen == [["enter"]]                                       # the step ran while the copy was held
    assert hold.log == ["enter", ("exit", True)]                    # released after the step, before the copy is gone
    run = hold.paths[0].parent
    rels = {p.relative_to(run).as_posix() for p in hold.paths}
    assert set(kpp.package_files(env.root, "b35")) <= rels          # P-1i-p: the package of the copy
    assert "config.json" in rels                                    # P-1i: the input of the card
    assert kpp.request_name("b35", "SELFRUN") in rels               # B44 P-1k / P-1i-r: every data file is held
    assert not run.exists()


def test_b43_p1i_liar_i1_rehash_input_swapped_before_the_hold_does_not_run(env):
    cfg = _cfg(env)

    def swap(paths):
        p = next(x for x in paths if x.name == "config.json")
        _unlock(p)
        p.write_text(SWAP, encoding="ascii")
    lr = Dropper(lambda s, c: None)
    k = _k(env, lr, copy_holder=RecHold(before=swap))
    r = k.launch(_pressed(env, k=k))
    assert r["result"] == "REFUSED" and r["code"] == "pkg_changed", r
    assert lr.calls == [] and cfg.read_text(encoding="ascii") == CARD


def test_b43_p1i_liar_i1p_rehash_package_file_swapped_before_the_hold_does_not_run(env):
    _cfg(env)
    pkg = sorted(kpp.package_files(env.root, "b35"))[0]

    def swap(paths):
        p = next(x for x in paths if x.relative_to(x.parents[len(Path(pkg).parts) - 1]).as_posix() == pkg)
        _unlock(p)
        p.write_bytes(p.read_bytes() + b"\nrem rival\n")
    lr = Dropper(lambda s, c: None)
    k = _k(env, lr, copy_holder=RecHold(before=swap))
    r = k.launch(_pressed(env, k=k))
    assert r["result"] == "REFUSED" and r["code"] == "pkg_changed", r
    assert lr.calls == []


def test_b43_p1i_liar_i1_added_file_planted_in_the_copy_before_the_hold_does_not_run(env):
    _cfg(env)

    def plant(paths):
        (paths[0].parent / "planted.json").write_text("{}", encoding="ascii")
    lr = Dropper(lambda s, c: None)
    k = _k(env, lr, copy_holder=RecHold(before=plant))
    r = k.launch(_pressed(env, k=k))
    assert r["result"] == "REFUSED" and r["code"] == "pkg_changed", r
    assert lr.calls == []


def test_b43_p1i_liar_hold_not_taken_does_not_run(env):
    _cfg(env)

    def refuse(paths):
        raise OSError(32, "sharing violation")
    lr = Dropper(lambda s, c: None)
    k = _k(env, lr, copy_holder=refuse)
    r = k.launch(_pressed(env, k=k))
    assert r["result"] == "REFUSED" and r["code"] == "pkg_changed", r
    assert lr.calls == []


def test_b43_p1i_liar_i1_platform_swap_and_restore_during_the_step(env):
    """The audit reproduction with the REAL hold. Windows: the rival cannot open the input for writing; the step reads
    the card bytes; GREEN is honest. Elsewhere (declared limit, §4): the swap succeeds and is put back before the end
    of the step; the KPP does not see it -- the test states that, so the limit cannot silently grow or vanish."""
    cfg = _cfg(env)
    got = {}

    def rival_then_step(script, cwd):
        p = cwd / "config.json"
        _unlock(p)
        try:
            with open(p, "r+b") as f:
                f.write(SWAP.encode("ascii"))
                f.truncate()
            got["rival"] = "wrote"
        except PermissionError:
            got["rival"] = "refused"
        got["step_read"] = p.read_text(encoding="ascii")
        if got["rival"] == "wrote":
            p.write_text(CARD, encoding="ascii")                        # put back before after_step
    k = _k(env, Dropper(rival_then_step))
    r = k.launch(_pressed(env, k=k))
    assert cfg.read_text(encoding="ascii") == CARD
    if os.name == "nt":
        assert got == {"rival": "refused", "step_read": CARD}
        assert r["result"] == "GREEN", r
    else:
        assert got == {"rival": "wrote", "step_read": SWAP}             # declared limit: detection only at the end
        assert r["result"] == "GREEN", r


def test_b43_p1i_liar_i2_platform_the_step_writing_an_input_never_ends_green_on_the_swap(env):
    cfg = _cfg(env)
    got = {}

    def step(script, cwd):
        p = cwd / "config.json"
        _unlock(p)
        try:
            p.write_text(SWAP, encoding="ascii")
            got["write"] = "done"
        except PermissionError:
            got["write"] = "refused"
    k = _k(env, Dropper(step))
    r = k.launch(_pressed(env, k=k))
    assert cfg.read_text(encoding="ascii") == CARD
    if got["write"] == "done":
        assert r["result"] == "RED" and r["code"] == "pkg_changed", r
    else:
        assert os.name == "nt" and r["result"] == "GREEN", r
