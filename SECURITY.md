# Security policy

Datadouble copies production databases into images that people outside
production use, so a bug that lets a real value through is a security bug,
not only a wrong result. Please report it privately.

## Reporting a vulnerability

Report it through GitHub's private vulnerability reporting:
[open a draft advisory](https://github.com/datadouble/datadouble/security/advisories/new).
Only the maintainers can see it. Please don't open a public issue, pull
request or discussion about it until a fix is released.

A good report says which version you ran, what you did, what you expected
and what happened. If real data is involved, describe it (a column's type,
its shape, how many rows) and never paste the values themselves.

We will acknowledge a report within three business days and keep you
informed as we work on it. When a fix is ready we publish a GitHub security
advisory with it and credit you, unless you would rather not be named.

## Supported versions

Until 1.0, fixes go into the latest minor release only. Today that is 0.2.x.
Upgrade to it to get a fix; the [changelog](https://datadouble.tightlinesoftware.com/project/changelog/) says how to move
from an earlier version.

## What counts

Report anything that lets data or access cross a line it shouldn't. For
example:

- an anonymization method, hook or rewrite that leaves real values in a
  built image when the spec says they should be changed;
- the PII scan or verify passing an image it should fail, because of a flaw
  in the check rather than an allow entry someone wrote;
- a survey, inquiry or refine session sending real values somewhere the
  docs say it doesn't, such as to a model, into the survey's log or to a
  browser that hasn't confirmed it may show them;
- getting into a refine session, or doing more in one than your token or
  role allows;
- secrets (source credentials, tokens, keys) written to logs, images,
  surveys or job output;
- a way around image signing or attestation, or a flaw in how Datadouble
  verifies them;
- a vulnerability in a dependency that Datadouble's code actually reaches.

These are not vulnerabilities, though we are glad to hear about them as
ordinary issues:

- a spec that keeps real values on purpose, through `keep_real`,
  `public_data` or an allow entry;
- a model's judgement of a column that a person then accepted;
- a refine session started without TLS, or listening beyond loopback,
  when the docs warn against it.

## How releases are protected

Each release's packages are published to PyPI by a trusted publisher, and
its container image is signed and attested. [Signing and
trust](https://datadouble.tightlinesoftware.com/ci-cd/#signing-and-trust) describes what is signed and how to
check it.
