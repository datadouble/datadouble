---
name: datadouble-export-gateway
description: Serve a production side's Datadouble export store to the non-production side over HTTPS, so fetch can read it with the http store - a web server such as nginx or Apache in front of the export directory, on a volume of its own, with basic auth from secret references, TLS and a ca_bundle for a private CA, file modes the server can read, and a network rule that admits only fetch's fixed address. Use when non-production can't mount the export store or reach S3, when fetch over http fails with 401, 403 or a certificate error, or when someone asks how to expose golden images to development safely.
---

# The export gateway

Follow `../RULES.md` throughout. `promote` is the one gate between
production and everywhere else, and the export store is what it lets out.
When non-production can neither mount that store nor reach it as S3, a web
server inside the production boundary serves the export directory over
HTTPS, and `fetch` reads it with the read-only `http` store. The web server
is then the only door, so it must serve the export and nothing else, to the
`fetch` job and nobody else.

The web server's configuration is not CI/CD configuration, so you may write
it in the team's infrastructure repository. The operator deploys it, and
creates every credential and certificate it uses (rule 6).

## 1. Give the export a volume of its own

Serve exactly the directory `promote.to`'s filesystem store writes, and
nothing above it:

- **Never the work directory.** It holds the source's extracted, raw
  production data while a build runs, and afterwards (`prune` keeps the
  newest generations' work directories).
- **Never the build store** (`store`). Its images have not passed
  `promote`'s checks of verification, strict levels and signature.
- On Kubernetes (Jenkins' Kubernetes agents, Argo CD), the work directory
  lives on the side's `datadouble` claim. Put the export on another claim,
  listed in the runtime's `claims` with its own `mount`, and point
  `promote.to` under that mount (see `datadouble-promote`). The web server
  mounts that claim alone, read-only.
- On machines, use a separate filesystem or share for the export, and make
  it the server's document root.

```yaml
runtime:
  kubernetes:
    claim: datadouble
    mount: /srv/datadouble
    claims:
      - claim: datadouble-export
        mount: /srv/export
promote:
  to:
    - filesystem:
        path: /srv/export/datadouble
        mode: "0640"
```

Keep the person's other runtime settings. Only jobs that start no engines
(`promote`, and `prune` of the export) may name paths on another claim, and
the claim exists only in production's namespace.

## 2. Let the server read what promote writes

The filesystem store gives every file it writes its `mode`, `"0640"` by
default, whatever the umask. Directories it creates get the mode plus the
search bit wherever the mode has the read bit (`0750`). Directories that
already existed keep their own mode.

- Look at the export's numeric owner and group (`ls -ln`), and run the
  server with that group: a user in the group on a machine, or the group's
  ID in the pod's `securityContext.supplementalGroups` on Kubernetes.
- Or set `mode: "0644"` on `promote.to`'s filesystem store, so any user can
  read the files. Modes that let anyone but the owner write (`"0664"`) are
  refused; never suggest one.
- Fix directories made before the mode was right once, by hand, or the
  server still gets `403` below them.

## 3. Configure the server

The server only needs to answer `GET` and `HEAD` for files:

- **No directory listing.** `fetch` finds each group's images through the
  `index.json` that `promote` writes under each `<spec>/<group>/`, never
  through a listing. Leave `autoindex` (nginx) or `Indexes` (Apache) off.
  If `fetch` finds no images, `curl` the group's `index.json` first
  (section 5). `fetch` treats a 404 there as an empty index, so a wrong
  `url` looks the same as a store nothing was promoted to. Promote again
  only once the URL is right, and never write an index by hand.
- **Read only.** No `PUT`, `DELETE` or WebDAV. Nothing writes through the
  server.
- **Basic auth.** Credentials go in a password file the operator creates
  (`htpasswd`) and mounts from a secret store; you never see the password.
  On the `fetch` side they are secret references:

    ```yaml
    fetch:
      from:
        http:
          url: https://exports.example.com/datadouble/
          auth:
            basic:
              username:
                env: EXPORT_USER
              password:
                env: EXPORT_PASSWORD
          ca_bundle: /etc/ssl/certs/internal-ca.pem
    ```

  `auth` also takes `bearer`, a token sent as `Authorization: Bearer`; the
  server or a proxy in front of it must then check that header itself.
  Define the variables as secrets on the non-production side only (rule 5);
  they read the export and nothing else.
- **TLS.** `auth` needs an `https://` URL; the `http` store refuses to send
  credentials in clear text. A certificate from the organization's own CA
  needs `ca_bundle`: a PEM file of that CA, present on the `fetch` runner.
  `ca_bundle` replaces the default trust (certifi's bundle, or
  `SSL_CERT_FILE` and `SSL_CERT_DIR`); it does not add to it.
- **Large files.** Archives can be many gigabytes. Allow long downloads and
  don't buffer them in memory. Don't compress them: `fetch` asks for
  `Accept-Encoding: identity` and hashes the bytes it receives.

A minimal nginx server, for example:

```nginx
server {
    listen 443 ssl;
    server_name exports.example.com;
    ssl_certificate     /etc/nginx/tls/tls.crt;
    ssl_certificate_key /etc/nginx/tls/tls.key;

    location /datadouble/ {
        alias /srv/export/datadouble/;
        autoindex off;
        limit_except GET { deny all; }
        auth_basic "datadouble export";
        auth_basic_user_file /etc/nginx/auth/htpasswd;
        allow 192.0.2.10;
        deny all;
        sendfile on;
    }
}
```

`limit_except GET` also allows `HEAD`. The `allow` line is the next
section's.

## 4. Admit only fetch's address

Basic auth alone lets anyone with the password in from anywhere the server
is reachable. Also limit the server, or a firewall in front of it, to the
address the `fetch` job connects from.

- **Fetch from a fixed address.** A Kubernetes pod connects from whichever
  node it runs on, or a cluster's NAT, so admitting it means admitting
  every node of the cluster and everything they run. Run `fetch` instead on
  one Docker host with a fixed address, and admit that address alone:
  generate it by itself with `--job fetch --agent docker` and that host's
  `--runner`. The other non-production jobs can stay pods. If that host
  mounts the spec's staging at another path than the spec names, add
  `--host-path <spec's dir>=<host's dir>` (see `datadouble-fetch`).
- Behind a load balancer or ingress, check that the server sees the client's
  own address (for example `externalTrafficPolicy: Local`, or the
  `X-Forwarded-For` header from a proxy you trust) before relying on an
  address rule.
- Ask the person which address `fetch` will use, and who manages the
  firewall. Don't pick the address yourself.

## 5. Check it end to end

From the `fetch` host, with the credentials in the environment from the
secret store (never typed into the command, never printed), read the index,
a channel and its summary, then download the smallest archive into a
scratch directory and compare its hash. Pass the credentials to `curl` on
standard input with `-K-`, or with a `--netrc-file` the operator provides,
never with `--user` on the command line, where any user of the host can
read them in the process list.
These files hold image names, generations and hashes, no data values; the
archive holds anonymized data, so check only its hash and never print its
contents.

```
base=https://exports.example.com/datadouble/shop/all   # <spec>/<group>; "all" without groups
get() {
    curl --fail --silent --show-error --cacert /etc/ssl/certs/internal-ca.pem \
        -K- "$@" <<<"user = \"$EXPORT_USER:$EXPORT_PASSWORD\""
}
get "$base/index.json"
get "$base/postgres-18/channels/latest.json"
get "$base/postgres-18/<directory>/<file_prefix>summary.json" \
    | jq '.archives[] | {key, size: .digest.size, sha256: .digest.sha256}'
scratch=$(mktemp -d)
get -o "$scratch/check.tar.gz" "$base/postgres-18/<directory>/<file_prefix>logical.tar.gz"
sha256sum "$scratch/check.tar.gz" && rm -r "$scratch"
```

The channel names the generation by ID; `index.json` lists each line's
generations with their `directory`, such as `20261204T151100Z-18.1` (by
default the build's start in UTC and the server version), and their
`file_prefix`, empty unless the spec's `layout` sets one. Take both from the
index entry with the channel's generation. The archive's path in the store is
its `key` in the summary. Pick the archive with the smallest `size` (often the logical one). Its hash
must match the summary's `digest.sha256`. Then check the refusals: without
credentials the server answers `401`; from another
address it refuses. Finally run the `fetch` job once by hand.

| What `fetch` or curl says | What it means |
|---|---|
| `HTTP 401` | Wrong or missing credentials |
| `HTTP 403` | The server can't read the file (section 2), or the address rule refuses this host |
| `HTTP 404` from curl on `index.json` | Wrong `url`, or nothing has been promoted to this store |
| "certificate verification failed" | `ca_bundle` doesn't trust the server's certificate |
| no images found | `fetch` reads a missing index as empty: curl `index.json`, fix the `url` if it 404s, and promote again only if the URL is right |
| hash mismatch | The server changed the bytes, such as compressing them; serve files as they are |

Finish with a summary: the directory and volume served, the server's
group or the `mode` chosen, the address admitted, the variables to define
as secrets on the non-production side, and the operator's steps (password
file, certificate, firewall).
