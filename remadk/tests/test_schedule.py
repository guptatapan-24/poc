from datetime import datetime, timezone

import pytest

from remadk import CronExpr, CronScheduler, Master


def _at(y=2026, mo=6, d=21, h=9, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=timezone.utc)


def test_parse_field_forms_and_matches():
    # every minute
    assert CronExpr.parse("* * * * *").matches(_at(mi=37))
    # specific minute/hour
    e = CronExpr.parse("30 9 * * *")
    assert e.matches(_at(h=9, mi=30))
    assert not e.matches(_at(h=9, mi=31))
    # step + range + list
    assert CronExpr.parse("*/15 * * * *").matches(_at(mi=45))
    assert not CronExpr.parse("*/15 * * * *").matches(_at(mi=46))
    assert CronExpr.parse("0 9-17 * * *").matches(_at(h=17))
    assert not CronExpr.parse("0 9-17 * * *").matches(_at(h=18))
    assert CronExpr.parse("0 0 1,15 * *").matches(_at(d=15, h=0, mi=0))


def test_dow_sunday_aliases_and_union_rule():
    # 2026-06-21 is a Sunday -> cron dow 0 (and 7)
    assert _at().weekday() == 6
    assert CronExpr.parse("0 9 * * 0").matches(_at())
    assert CronExpr.parse("0 9 * * 7").matches(_at())
    # both dom and dow restricted -> union: dom matches even if dow doesn't
    e = CronExpr.parse("0 9 21 * 1")  # day 21 OR Monday
    assert e.matches(_at(d=21))           # dom hit (21st)
    assert e.matches(_at(d=22, h=9))      # dow hit (June 22 2026 is Monday)
    assert not e.matches(_at(d=23, h=9))  # neither (23rd, Tuesday)


def test_bad_expr_rejected():
    with pytest.raises(ValueError):
        CronExpr.parse("* * * *")        # 4 fields
    with pytest.raises(ValueError):
        CronExpr.parse("* * * * 1/0")    # zero step


@pytest.mark.asyncio
async def test_scheduler_fires_due_job_once_per_minute(fm, tc):
    master = Master("orch", max_steps=4, model=fm(tc("finish", {"summary": "ok"}, "f")))
    sched = CronScheduler()
    sched.add("nightly", "* * * * *", master, "do the thing", thread_id="cron-1")

    at = _at(h=3, mi=0)
    fired = await sched.tick(at)
    assert len(fired) == 1
    assert fired[0]["job"] == "nightly"
    assert fired[0]["result"]["text"]  # the Master actually ran

    # same minute again -> no re-fire
    assert await sched.tick(at) == []
    assert sched.jobs[0].fire_count == 1


@pytest.mark.asyncio
async def test_scheduler_skips_non_matching(fm, tc):
    master = Master("orch", max_steps=4, model=fm(tc("finish", {"summary": "ok"}, "f")))
    sched = CronScheduler()
    sched.add("morning", "0 9 * * *", master, "go")
    assert await sched.tick(_at(h=8, mi=0)) == []   # not 9am
    assert len(await sched.tick(_at(h=9, mi=0))) == 1


def test_duplicate_job_name_rejected(fm, tc):
    master = Master("orch", max_steps=4, model=fm(tc("finish", {"summary": "ok"}, "f")))
    sched = CronScheduler()
    sched.add("j", "* * * * *", master, "x")
    with pytest.raises(ValueError):
        sched.add("j", "* * * * *", master, "y")
