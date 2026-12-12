# Using Datadouble

This section is about running Datadouble and wiring it into a team's
pipelines. The design behind it, and the reasons for it, are in the Design
section.

If you are new, start with the quickstart. It builds a golden image on your
own machine and introduces the ideas the other pages assume.

## Getting started

- [Quickstart](quickstart.md): a golden image from a small PostgreSQL
  database on your own machine, in a few minutes.
- [Example repository](example-repository.md): a complete pipeline, both
  sides of the privacy boundary, to clone and run.

## Setting up a pipeline

- [Surveying a pipeline's source](survey.md): the first pass at a
  pipeline's specs on a large database, from `datadouble survey`: sizes,
  clutter, and rules for the personal data it finds, for people to review.
- [AI-assisted surveys](ai-assisted-survey.md): a generative model
  inside your boundary judges every table for personal data, so reviewers
  check a list instead of reading every column.
- [Spec sizes](spec-sizes.md): a micro, a QA and a staging copy from one
  spec, with `extends`, and the lock each size uses.
- [Running a refine session](refine.md): one process that holds a
  pipeline's survey while people and agents ask the source questions,
  propose rules and decide them. The [refine session API](refine-api.md)
  lists its endpoints.
- [Extensions, plugins and modules](source-requirements.md): sources that
  use more than the bare server, and the images their copies need.
- [CI/CD libraries](ci-cd-libraries.md): jobs for GitHub Actions, GitLab
  CI, Jenkins and Argo CD, written by `datadouble ci init`.
- [Agent skills](agent-skills.md): the Claude Code plugin that sets a
  pipeline up for you.

## Reference

These pages are generated from the code, so they always match it.

- [Spec reference](spec-reference.md): all spec configuration options,
  generated from the JSON Schema.
- [CLI reference](cli-reference.md): every command and option, generated
  from the CLI.
