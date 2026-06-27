import pytest

from remadk import Agent, Supervisor


@pytest.mark.asyncio
async def test_supervisor_fans_out(fm, tc):
    a = Agent("alpha", model=fm(tc("finish", {"summary": "A done"}, "a")), mode="single_shot")
    b = Agent("beta", model=fm(tc("finish", {"summary": "B done"}, "b")), mode="single_shot")
    sup = Supervisor([a, b])
    res = await sup.run({"alpha": "t1", "beta": "t2"})
    assert res == {"alpha": "A done", "beta": "B done"}


@pytest.mark.asyncio
async def test_supervisor_rejects_unknown_agent(fm, tc):
    a = Agent("alpha", model=fm(tc("finish", {"summary": "x"}, "a")), mode="single_shot")
    sup = Supervisor([a])
    with pytest.raises(KeyError):
        await sup.run({"ghost": "t"})
