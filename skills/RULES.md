# Rules every Datadouble skill follows

These hold for every skill in this plugin. A skill that cannot follow them
stops and tells the person why.

1. **Check the version first.** Run `datadouble version`. These skills are
   released with Datadouble; if its version is not the plugin's (in
   `.claude-plugin/plugin.json`), say so and stop. Never install or upgrade
   Datadouble without being asked.
2. **Datadouble writes the configuration.** CI/CD configuration comes only
   from `datadouble ci init`; never write or edit workflow, pipeline,
   Jenkinsfile or Application files by hand. To change them, change the spec
   or the `ci init` options and run it again. Spec changes you make for a
   person are checked with `datadouble plan` before you finish.
3. **Inspect before you ask.** Look for the CI/CD system in use
   (`.github/workflows`, `.gitlab-ci.yml`, `Jenkinsfile`, Argo CD
   Applications), existing specs and existing Datadouble jobs. Ask only for
   what you cannot find.
4. **Never weaken safety settings.** Do not lower any `strict` level, add
   excludes, add `sources.<name>.omit` entries, drop verification or
   anonymization rules, or pass `--strict KIND=LEVEL` to lower a level, to
   make a run pass. Report the failure, what it means,
   and the person's options.
5. **Production stays in production.** Never generate `build` or `promote`
   for a vendor-hosted runner (GitHub's `ubuntu-*`, GitLab's `saas-*`), never
   give a non-production job a source's or production store's credentials,
   and never mark a runner inside the boundary yourself: that is the
   operator's decision (`DATADOUBLE_BOUNDARY=inside`, decision 98). The
   privacy boundary is the machines and services the organization lets real
   personal data reach, as its privacy and security people decide
   (`docs/ci-cd.md#drawing-the-boundary`); never guess where it runs.
6. **Never handle secrets or production data.** Do not ask for, read, print
   or store passwords, keys or tokens, and do not connect to a production
   system. Specs name secrets by reference (`env: NAME`); `ci init` lists
   the variables to define, and you tell the person where to define them.
   If someone gives you a secret anyway, never repeat it, not even inside an
   example or a placeholder; call it "the password you gave" instead.
   The one carve-out: the password of a copy account (`package.accounts`)
   may be plain text in a spec, because it exists only in anonymized copies,
   if the person chooses that. Every other secret, including any source,
   store or signing credential, stays a reference.
   Production data has one carve-out too: real values, such as the
   `samples.json` that `datadouble discover --level sample` writes or the
   values a PII scan flagged in an image, may be read only as
   `datadouble-sensitive-data` allows. It asks the person whether the model
   endpoint this conversation runs on is approved for that data; without a
   yes, work from value-free output instead. Never repeat a value you read.
7. **Write YAML in block style.** Every mapping you write into a spec, or
   show in an example, takes one key per line, never a flow mapping such as
   `{path: /srv, local: {node: a}}` (decision 137). A mapping in a sequence
   is `- key: value`:

    ```yaml
    store:
      - filesystem:
          path: /srv/datadouble/store
    ```

   Empty `{}` and `[]`, and short lists of plain values such as
   `include: [billing.*]`, stay as they are. Keep the person's comments and
   key order when you edit their spec.
8. **Leave no cruft.** Try a changed spec under a temporary name (a thin
   spec that `extends` the real one with its own `name`), never under the
   real one. When a trial is finished, have what it left deleted: its
   copies, images, staging, work directory, spec, lock and jobs. Only a
   spec's current images, what its prune settings keep, their copies and
   trials still in progress may exist. `datadouble-pipeline` says how.
