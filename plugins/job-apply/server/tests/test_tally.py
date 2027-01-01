"""tally.py: a pass's seconds by part, a part timed inside another taken out of the outer one."""

import asyncio

from job_apply import tally


def test_a_part_inside_another_takes_its_time_out_of_it():
    async def go():
        spent = tally.begin()
        with tally.part("answer"):
            await asyncio.sleep(0.2)
            with tally.part("settle"):
                await asyncio.sleep(0.3)
        tally.new_tab_waited()
        return spent.said()

    said = asyncio.run(go())
    assert 0.2 <= said["answer"] < 0.3 and said["settle"] >= 0.3 and said["newtab"] == 1, said
    assert abs(said["answer"] + said["settle"] - said["all"]) < 0.11, said


def test_with_no_pass_nothing_is_counted():
    async def go():
        with tally.part("fill"):
            await asyncio.sleep(0)
        tally.new_tab_waited()

    asyncio.run(go())
