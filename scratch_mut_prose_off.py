"""Mutation probe: prose parsing disabled entirely.

Expected: the phantom-prose tests go red, the object-kind tests stay green.
"""


def pytest_configure(config):
    from hermes_cli import kanban_db_code_guards as guards

    guards.reported_prose_commits = lambda text, field="result": []
