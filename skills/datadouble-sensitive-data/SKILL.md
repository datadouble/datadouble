---
name: datadouble-sensitive-data
description: Decide whether this conversation may see real values from a production source or a golden image - personal data, health data (PHI), or data under GDPR, CCPA or similar laws - and how to work when it may not. Use before any step that would print, sample or read real values: discover's sample level, looking at what a PII scan flagged, checking a free-text or JSON column's contents, or reading rows of an image. Other skills send you here.
---

# Real values and the model that sees them

Follow `../RULES.md` throughout. This skill is the gate in rule 6: it says
when you may read real values, and how to work when you may not.

## Why the model matters

Everything a command prints, and every file you read, goes to the model
this conversation runs on, through the provider and endpoint serving it.
Running a command inside the production boundary does not keep its output
there. So the question is never only "where does this command run?" but
"which model, at which provider, in which region, under which contract, will
read what it prints?"

Values sent to a model can be stored by the provider, read by its staff for
abuse review, kept in logs, or, under some consumer terms, used to train
future models. An organization that holds personal or health data usually
allows only some endpoints to see it, under contracts that rule those out.

## 1. Find out what the values are

Before reading anything, name what the values could hold, from the spec,
the lock, discover's bundle or the person:

- **Personal data**: names, emails, phone numbers, addresses, IP addresses,
  identifiers, free text people typed.
- **Health data**: anything about a person's health, care or payment for
  care. In the US, held by a covered entity or its business associate, this
  is protected health information (PHI) under HIPAA.
- **Special categories** under GDPR (health, biometrics, religion, sexual
  orientation and others), and "sensitive personal information" under
  California's CPRA. Some US states regulate consumer health data outside
  HIPAA, such as Washington's My Health My Data Act.
- **Where the people are**: the EU, EEA, UK or Switzerland (GDPR and its
  equivalents), California and other US states with privacy laws, Canada
  (PIPEDA, Quebec's Law 25), Brazil (LGPD), China (PIPL), India (DPDP) and
  so on. The law follows the people the data is about, not where the
  database runs.

Values that are anonymized, such as a golden image's fake emails, are not
personal data, but a scan finding in an image means some may not be. Treat
an image's flagged values as real until you have seen otherwise.

## 2. Find out what this conversation runs on

Look, without printing any credential:

- Claude Code: `CLAUDE_CODE_USE_BEDROCK`, `CLAUDE_CODE_USE_VERTEX` or
  `CLAUDE_CODE_USE_FOUNDRY` set to `1` mean a cloud provider's endpoint, in
  the region `AWS_REGION` or `CLOUD_ML_REGION` names. `ANTHROPIC_BASE_URL`
  means a gateway the organization runs. None of them means Anthropic's own
  API, under the login or key the session uses. Check with
  `env | grep -E '^(CLAUDE_CODE_USE_[A-Z]+|ANTHROPIC_BASE_URL|AWS_REGION|CLOUD_ML_REGION)='`,
  never with a command that prints keys or tokens.
- Other agents: ask the person, or read the agent's own settings.

You cannot see which organization a login belongs to, or what contract
covers it. Ask the person, and say what you found:

> This conversation runs on <provider/endpoint, region>. Before I read real
> values from <source or image>, which may hold <personal data / PHI / EU
> residents' data>: is this endpoint approved for that data, under your
> organization's agreement?

## 3. What an approved endpoint needs

The person, or their privacy or security team, decides. These are what they
usually check; name the ones that apply, never rule on them yourself:

- **No training on the data, and limited retention.** Business and API
  terms usually exclude training; consumer plans may not, or may let the
  user opt in. Zero data retention, where offered, keeps prompts out of the
  provider's storage.
- **HIPAA (PHI):** a business associate agreement (BAA) with the provider
  that covers this service and configuration. Some features and endpoints
  are outside a provider's BAA. Even then, read the minimum necessary.
- **GDPR and its equivalents:** a data processing agreement, processing in
  a region the organization allows (an EU region for EU data, if its
  policy requires one), and a lawful transfer mechanism for anywhere
  else. Special-category data may need more.
- **CCPA/CPRA and other US state laws:** a service-provider or processor
  contract with the provider.
- **Localization laws**, such as China's PIPL: the data may not leave the
  country at all, so only a model inside it qualifies.

A model the organization runs itself, inside its own perimeter or cloud
account, avoids most of these questions. It is often the right place for
this work.

## 4. Work in the way the answer allows

**The person confirms the endpoint is approved for this data.** Read real
values, the minimum the question needs:

- Aggregate where the data is. Count, group and classify with a script
  that runs next to the data, and print values only for the few rows the
  question is about.
- Print a short excerpt around a match, not whole documents or rows.
- Never copy a value into a spec, a commit, an issue, a pull request, a
  summary or anything else that leaves the conversation. Describe it
  instead: "a mail server's IPv6 address in a `Received:` header".
- Note in your summary what you read, from where, and that the person
  approved the endpoint.

**It isn't approved, or the person is unsure.** Don't read values. Instead:

- Work from what Datadouble writes without values: plan output, the lock,
  discover's profile-level bundle, verify's report, which names columns,
  JSON paths and counts.
- Write the script, and have the person run it where the data is and read
  the output themselves. Output they paste back, or run through the
  conversation (for example with a `!` command in Claude Code), reaches the
  model like any other output. Have the script write to a file inside the
  boundary, and ask the person what they learned, in their own words.
- Suggest moving the step to an approved endpoint: another conversation on
  a model the organization approved, or a tool it provides that runs such a
  model next to the data and returns only findings.
- A subagent or a different model in the same conversation usually goes
  through the same provider and endpoint, so it does not change the answer.

Never decide on your own that an endpoint is approved, never suggest
wording that sounds like an approval, and never read values first and ask
afterwards.

## Models that Datadouble itself runs

`datadouble discover` sends sampled values to a model too: whole sampled
rows to a generative model the organization hosts, or free text to the span
model. A build whose `scrub` rules list `person` or `address` sends every
value of those columns to the span model. That is a different model from the one this conversation runs on, and
it runs inside the boundary: the machine's owner lists the models it allows
in the file `DATADOUBLE_MODELS` names, and only kinds, labels, scores and
positions come back. Reading the bundle, the plan or the build's output is
not reading real values. Don't add a hosted
endpoint to that list, or tell the person to, without the approval
described above; `docs/using/choosing-models.md` explains the list for
people.

## 5. Inside the boundary, read only

When you inspect real data, read the failed generation's work directory
through a read-only mount, or read a copy of it. Never connect to the
production source itself, not even with a read-only account (rule 6).
Remove anything you start for it, such as a pod or a scratch database, when
you're done, and tell the person what you removed.
