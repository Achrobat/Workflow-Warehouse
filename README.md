# Workflow Warehouse

Shared GitHub Actions for GTNH mods. The workflows live here, and each mod repository only has small caller files that point to them. Change a workflow here and every repository gets the change.

## Set up a repository

1. Choose its workflows with the `Org-Workflows` custom property.
2. Copy the matching files from [`templates`](templates) into the repository's `.github/workflows` folder. Keep the file names, workflow names and job ids, because the rulesets and follow-up checks look for them.
3. Delete the old callers that these files replace.

| `Org-Workflows` | What it does | Caller files |
| --- | --- | --- |
| Build and Test | Builds the mod, runs its tests and starts a server | `ci.yml` |
| Optimize Images | Compresses changed PNGs | `ci.yml` |
| Release Tags | Publishes a release for each tag | `ci.yml` |
| Label Tests | Checks a pull request's labels and approvals | `label-test.yml`, `label-test-review-refresh.yml` |
| Fullpack Test | Waits for required pull requests and tests the mod in the latest daily pack. Needs Build and Test | `build-and-test.yml` and `checks.yml` instead of `ci.yml`, plus `post-build.yml` |
| Linkage Check | Looks for changes that break other mods in the pack. Needs Build and Test | `linkage-check.yml` |
| None | Nothing | None |

A repository listed in [`routes.toml`](routes.toml) uses its entry there and ignores the property.

`python3 render.py GTNewHorizons/<repository>` writes the right caller files to `out` for a listed repository. For any other repository, add `--workflows "Build and Test" "Release Tags"`. It never changes the repository itself.

## Settings

Set these in `routes.toml`, for example `build.timeout = 150`.

**Build and Test**

| Setting | Default | |
| --- | --- | --- |
| `build.timeout` | `90` | Seconds the server may run |
| `build.workspace` | `setupCIWorkspace` | Or `setupDecompWorkspace` |
| `build.java-distribution` | `zulu` | Or `temurin` |
| `build.cache-rfg` | `false` | Cache the decompiled game |
| `build.client-only` | `false` | Skip the server |
| `build.disable-server-auto-stop` | `false` | Don't send `stop` to the server |
| `build.disable-spotless-pr` | `false` | Don't open formatting fix pull requests |
| `build.disable-test-comment` | `false` | Don't comment with test results |
| `build.horizonqa` | `false` | Run Horizon-QA |
| `build.horizonqa-tests` | empty | Only run these Horizon-QA tests |
| `build.horizonqa-allow-no-tests` | `false` | Pass when Horizon-QA finds no tests |
| `build.external-deps-inclusion` | `false` | Use builds from required pull requests |
| `build.branches` | `master`, `main`, `release/**` | Branches to build. Update the caller to match |
| `build.merge_group` | `false` | Build in the merge queue |

To change `timeout`, `java-distribution` or `cache-rfg` without a pull request here, set the repository variable `WAREHOUSE_BUILD_SETTINGS`, for example `{"timeout": 180}`.

**Release Tags**

| Setting | Default | |
| --- | --- | --- |
| `release.workspace` | `setupCIWorkspace` | Or `setupDecompWorkspace` |
| `release.tags` | `*` | Tags to release |
| `release.secret_names` | all four | Publishing secrets to use |

Releases run for repositories with `release` in `routes.toml`, or Release Tags in `Org-Workflows` if they aren't listed there. Remove the old release caller in the same pull request, or both will publish the same tag.

**Linkage Check** runs unless the variable `BYTESEARCH_LINKAGE_ENABLED` is `false`. Remove the old Build and Test caller first, because it runs its own.

**Label Tests** uses the rules in [Label-Sync-GTNH](https://github.com/GTNewHorizons/Label-Sync-GTNH).

## Forks and other organizations

Outside GTNH, Build and Test and Optimize Images are available and never write to the repository. Turn them on with the commented `workflows` lines in `ci.yml`. A personal fork that doesn't do this runs nothing.

## Changing Warehouse

```
python3 -m unittest discover -s tests -v
```
