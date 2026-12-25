# Vendored sources

Copied in so the build uses exactly the code that was reviewed, and keeps
working if a repository disappears.

| Folder | Source | Commit |
|---|---|---|
| `reolink-unifi-protect` | https://github.com/woutersteegers/reolink-unifi-protect | `14486365078a31b82311bd80966aab0b124167fe` (19 Dec 2026) |
| `flvlib3` | https://github.com/zkonge/flvlib3 | `5f7ba118afb25da3b2053fe8caa3e0e0eefe7c07` |

Left out: upstream's docs, tests, compose files and the optional Node "AI
sidecar"; flvlib3's command line scripts, man pages and tests. The copied files
are unchanged. `../patches/apply.py` makes the only change, during the build.
