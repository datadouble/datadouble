# Example repository

The quickstart builds one image by hand. A real pipeline does more: it builds
and promotes images inside the production boundary, then fetches them and
makes copies outside it, all from CI jobs. The example repository shows that
whole pipeline working, so you can see how the pieces fit before you set up
your own.

## What's in it

[datadouble/example-pipeline](https://github.com/datadouble/example-pipeline)
is a complete pipeline for a small shop database. It holds:

- two specs, `shop.yml` and a micro size that extends it (see
  [spec sizes](spec-sizes.md)), each with its catalog lock;
- the GitHub Actions workflows that `datadouble ci init` wrote, for both sides
  of the production boundary;
- a way to run them all on one machine from a fresh clone.

## Running it

```
git clone https://github.com/datadouble/example-pipeline
cd example-pipeline
make demo
```

You need Docker, git and make. It works the same on Linux and macOS.

`make demo` runs inside a Linux container that plays the self-hosted runner,
and that container brings `act`. The demo builds the Datadouble image from a
checkout of datadouble/datadouble, starts a throwaway source, and makes a
signing key pair. Then it runs the workflows with `act`, the way a
self-hosted runner would. For each spec, they run in pipeline order:

1. Inside the boundary: build an image, then promote it.
2. Outside the boundary: fetch the image, make an on-demand copy for a pull
   request, then release that copy.
3. On both sides: prune old images.

The `activate` workflow, which rolls staging back by hand, is the only one
the demo doesn't run.

Everything the demo makes goes under `/var/tmp/example-pipeline` on the
Docker host, and the demo removes it at the end. On macOS, the Docker host is
Docker's Linux virtual machine, not your Mac.

The repository's README walks through each file.
