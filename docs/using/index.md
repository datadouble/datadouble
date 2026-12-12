# Guides

These pages cover running Datadouble and wiring it into a team's pipelines,
one task at a time. They assume the ideas on the [concepts](../concepts.md)
page.

If you are new, start with [writing a spec with survey and
refine](survey-and-refine.md), which takes a real database from nothing to
a built image. To see the build itself on a small database first, follow
the [quickstart](quickstart.md), which writes its spec by hand and follows
the image all the way to a copy a developer can connect to.

## Writing the specs

- [Surveying a pipeline's source](survey.md): what `datadouble survey`
  reads, records and renders, how sure its findings are, and the load it
  puts on the source.
- [AI-assisted surveys](ai-assisted-survey.md): a generative model
  inside your boundary judges every table for personal data, so reviewers
  check a list instead of reading every column.
- [Choosing the models survey and verify use](choosing-models.md): the
  machine's model list, and how a spec picks from it.
- [Running a refine session](refine.md): starting a session, reaching it
  safely, tokens and roles, starting from hand-written specs, inquiries,
  the web view, agents and the MCP server, and pulling the survey.
- [Spec sizes](spec-sizes.md): a micro, a QA and a staging copy from one
  pipeline, with `extends`, and the lock each size uses.
- [Extensions, plugins and modules](source-requirements.md): sources that
  use more than the bare server, and the images their copies need.

## Running the pipeline

- [CI/CD libraries](ci-cd-libraries.md): jobs for GitHub Actions, GitLab
  CI, Jenkins and Argo CD, written by `datadouble ci init`.
- [Agent skills](agent-skills.md): the Claude Code plugin that sets a
  pipeline up for you.
- [Example repository](example-repository.md): a complete pipeline, both
  sides of the privacy boundary, to clone and run.

## Reference

The spec and CLI references are generated from the code, so they always
match it.

- [Spec reference](spec-reference.md): all spec configuration options,
  generated from the JSON Schema.
- [CLI reference](cli-reference.md): every command and option, generated
  from the CLI.
- [Survey format](../survey-format.md), [inquiries](../inquiries.md),
  [rendering specs from a survey](../survey-rendering.md) and the
  [refine session API](refine-api.md): how surveys and refine sessions work
  in full.
- [Anonymization](../anonymization.md), [subsetting](../subsetting.md),
  [excludes and strict mode](../excludes-and-strict-mode.md) and
  [files](../files.md): every rule a spec can give, and how a build applies
  it.
