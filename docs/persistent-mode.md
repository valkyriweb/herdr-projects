# Persistent effort in shepherdr-task

Use **Persistent** for a long Codex task on GPT-6.3 Astra or Astra 200k. A run can
last up to 24 hours and use much more of your subscription than a shorter turn.
Each reviewer and each scheduled run consumes its own allowance. Check usage
with `/status` in Codex.

Choose **Codex** in the task agent or reviewer settings, pick the matching
GPT-6.3 Astra model, then choose **Persistent** under **Effort**. For the
personal ClawRouter route, select the ClawRouter model and keep
`--profile=clawrouter-personal` in the task's extra Codex flags. With that
profile already configured, you can also add a single task from the CLI.

```sh
shepherdr-task add 'Check the migration' --agent codex \
  --model clawrouter/gpt-6.3-astra-200k --flags=--profile=clawrouter-personal \
  --effort persistent
```

Both model names work with or without the `clawrouter/` prefix. The profile
chooses the provider. Shepherdr never switches providers to obtain this effort.
Use `edit` or `start` with `--effort persistent`, or `--set effort=persistent`
on `add` or `edit`. For a reviewer, use `--reviewer codex`, `--reviewer-model`
with the same model, and `--reviewer-effort persistent`.

`show --json` reports the effective effort. `--effort default` removes the
task override and follows Settings, then the named Codex profile. If that
profile already selects Persistent, use `--effort high` to turn it off for
the next start. Change the reviewer and any saved Settings picks separately.
An existing run keeps its launch settings. No automatic effort choice enables
Persistent.
