# SPDX-License-Identifier: MIT
"""The action of every module of the collection: it gives the module the key of its task."""

from __future__ import annotations

from ansible.plugins.action import ActionBase


def task_key(play: str, host: str, task: str) -> str:
    """The key of a task: its play, its host and its name. A later run of the same task finds
    a run that was in doubt through it."""
    return f"{play}\n{host}\n{task}"


class ActionModule(ActionBase):
    """Adds ``_bigip_task`` to the arguments, then runs the module."""

    _supports_check_mode = True
    _supports_async = True

    def run(self, tmp=None, task_vars=None):
        task_vars = task_vars or {}
        result = super().run(tmp, task_vars)
        play = self._task.get_play()
        name = self._task.get_name(include_role_fqcn=True) or self._task.get_path()
        args = dict(self._task.args)
        args["_bigip_task"] = task_key(
            play.get_name() if play is not None else "",
            str(task_vars.get("inventory_hostname", "")),
            name,
        )
        result.update(
            self._execute_module(
                module_name=self._task.resolved_action or self._task.action,
                module_args=args,
                task_vars=task_vars,
                wrap_async=self._task.async_val and not self._connection.has_native_async,
            )
        )
        return result
