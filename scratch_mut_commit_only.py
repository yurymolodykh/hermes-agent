"""Mutation probe: prose acceptance narrowed back to committish-only objects.

Expected: the two object-kind tests go red, the phantom test stays green.
"""


def pytest_configure(config):
    from hermes_cli import kanban_db_code_guards as guards

    def _commit_only(repo, sha):
        return guards._commit_state(repo, sha) != "missing"

    guards._object_exists = _commit_only
