# Agent skills

You can have a coding agent set up Datadouble for you. Datadouble ships a
Claude Code plugin whose skills set up a pipeline, or any part of one, in a
team's own repositories. The design is in
[agent skills](../agent-skills.md).

## Install

This repository is the plugin's marketplace. Add it, then install the
plugin from it:

```
/plugin marketplace add datadouble/datadouble
/plugin install datadouble@datadouble
```

## Ask for what you need

Then ask in plain words. For example:

- "set up the Datadouble pipeline for datadouble/shop.yml in our GitLab CI"
- "copy the avatars from our uploads too"
- "what personal data does our spec miss?"
- "roll staging back to yesterday's image"
- "the build failed its PII scan; what is it finding?"

The agent picks the skill that fits:

| Skill | Sets up |
|---|---|
| `datadouble-pipeline` | Everything, in order, with one summary at the end |
| `datadouble-spec` | The spec, checked with `datadouble plan`, and re-locking through the `lock` job with the changes reviewed for personal data |
| `datadouble-survey` | A first spec for a large database, from [`datadouble survey`](survey.md) and a [refine session](refine.md): sizes, excludes and the personal data the spec misses, judged by a model inside the boundary when one is listed ([AI-assisted surveys](ai-assisted-survey.md)) |
| `datadouble-refine` | An agent's part in a [refine session](refine.md#mcp), through its MCP server: inquiries, proposals with reasoning and answers, with acceptance left to people |
| `datadouble-files` | File trees, with each `find` expression explained and tried first |
| `datadouble-build`, `datadouble-promote` | The production jobs, `lock` among them |
| `datadouble-verify` | A build that fails or warns at verify: what each finding means, and a rule, hook or narrow allow entry to fix it |
| `datadouble-sensitive-data` | Whether this conversation may see real values at all, and how to work when it may not |
| `datadouble-export-gateway` | A web server that serves the export store to non-production over HTTPS, for `fetch` |
| `datadouble-fetch`, `datadouble-provision`, `datadouble-release`, `datadouble-activate` | The non-production jobs |
| `datadouble-prune` | Retention, with a `prune` job on each side of the boundary |

## What the skills won't do

Every skill follows the same rules, in `skills/RULES.md`:

- CI/CD configuration comes only from `datadouble ci init`;
- safety settings are never weakened to make a run pass;
- production jobs never go on a vendor-hosted runner;
- the skills never handle secrets or connect to production;
- they read real values, such as what a PII scan flagged, only after you confirm that the model the conversation runs on is
  approved for that data, and never repeat them;
- a trial of a changed spec runs under a temporary name, and the skills
  remove what it leaves once it is finished.

Asked to break one of these, the agent explains why it won't, and what to do
instead.

The rule about real values exists because everything the agent reads goes to its model,
through the provider and endpoint that serve it. Whether that endpoint may
see personal or health data depends on your organization's agreement with
the provider, which the agent cannot see. When the answer is no, or you
don't know, the agent works from Datadouble's value-free output (the plan,
the lock, the pipeline's survey, the verification report) and writes scripts
for you to run where the data is.

## Versions and other agents

The skills are released with Datadouble. Each one checks that `datadouble
version` matches the plugin's before it starts.

The plain skill directories under `skills/` work with any agent that reads
the Agent Skills format.
