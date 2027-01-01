"""tally.py: a pass's seconds by part, a part timed inside another taken out of the outer one."""

import asyncio
from types import SimpleNamespace

from job_apply import tally


def test_a_part_inside_another_takes_its_time_out_of_it(monkeypatch):
    """(by a clock of the test's own: a busy machine's sleep of 0.2 s took 0.3, CI's Windows, Jan 1)"""
    now = [100.0]
    monkeypatch.setattr(tally, "time", SimpleNamespace(monotonic=lambda: now[0]))

    async def go():
        spent = tally.begin()
        with tally.part("answer"):
            now[0] += 0.2
            with tally.part("settle"):
                now[0] += 0.3
        tally.new_tab_waited()
        return spent.said()

    assert asyncio.run(go()) == {"all": 0.5, "answer": 0.2, "settle": 0.3, "newtab": 1}


def test_with_no_pass_nothing_is_counted():
    async def go():
        with tally.part("fill"):
            await asyncio.sleep(0)
        tally.new_tab_waited()

    asyncio.run(go())
