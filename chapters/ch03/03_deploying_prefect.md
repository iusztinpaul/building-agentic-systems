# Deploying Prefect

This is the guide used to deploy the Prefect pipelines to Prefect Cloud from Chapter 3, section `3.3 Deploying the pipelines to Prefect Cloud` of the book. It assumes the MongoDB Atlas cluster from [Deploying MongoDB](02_deploying_mongodb.md) is up and `make env-status` prints `prod`.

## Serving the Prefect deployments

Prefect's `run_deployment` function can only dispatch deployments registered with Prefect. `_active_deployment_specs` returns the list of registered Prefect flows, coupled with other metadata such as their names, tags, and cron rules. Transforming a flow into a Prefect deployment is as easy as calling `flow.to_deployment(...)`. The next step is to register the deployment in a place where it can be executed. Via the `serve()` command, you can easily transform any machine into a worker that executes the registered Prefect deployments. This is the equivalent of having a remote function that can execute the code within the flow.

In our use case, we will use the `serve()` logic just to start a local server that executes the registered Prefect deployments for development purposes. But you can just as well run it on any reserved machine you have access to, as long as it can reach the cloud Prefect control plane that orchestrates it.

**The local serve entrypoint, from [apps/memory/src/tree/orchestrator.py](../../apps/memory/src/tree/orchestrator.py):**

```python
from prefect import serve


def build_deployments() -> list:
    return [
        spec.flow.to_deployment(
            name=spec.name, tags=spec.tags, schedules=spec.schedules()
        )
        for spec in _active_deployment_specs()
    ]


def serve_deployments(limit: int) -> None:
    configure_opik()
    serve(*build_deployments(), limit=limit)


if __name__ == "__main__":
    serve_deployments(app_config.concurrency.runner_global_limit)
```

Within the `_active_deployment_specs` function we load all our Prefect deployment specs, and drop the ones the current config deactivates (`activated=False`), such as dream consolidation in `rag` mode. This matters because Prefect's Cloud free tier gives you a maximum of 5 deployments, and the core set spends all 5 slots. The function also takes an optional `groups` argument that narrows the set to whole pipelines (`data` or `memory`) by the identity tag every spec already carries; it is used by the cloud deploy path, while the local `serve()` registers everything.

Within `_DEPLOYMENT_SPECS` we define all your deployment specs, where a `_DeploymentSpec` is a wrapper over a Prefect flow, packaging important metadata such as the flow's name, tags and optional scheduling parameters. We scheduled the end-to-end `offline-pipeline` deployment to run every night at 03:00 UTC via the `"0 3 * * *"` cron job (`prefect.offline_cron` in the YAML), and the `dream-consolidation-all-users` deployment an hour later at 04:00 UTC. The offline schedule ships paused (`prefect.offline_cron_active: false`): it is still registered, just inactive, so flipping the flag to `true` and deploying again turns it on. Dream consolidates the knowledge graph, so it is activated only in `graphrag` mode; in `rag` mode only the other 4 deployments are registered. Via the `TAGS_DATA_OFFLINE`/`TAGS_ONLINE_PIPELINE`/`TAGS_OFFLINE_PIPELINE` constants we flag the deployments as data-pipeline / memory-pipeline + offline/online, to easily filter the runs within Prefect.

**The topology registry, from [apps/memory/src/tree/orchestrator.py](../../apps/memory/src/tree/orchestrator.py):**

```python
from prefect import Flow
from prefect.schedules import Cron


@dataclass(frozen=True)
class _DeploymentSpec:
    flow: Flow
    name: str
    entrypoint: str  # cloud only: the repo path the worker clones
    tags: list[str]
    cron: str | None = None
    cron_active: bool = True  # false registers the schedule paused
    schedule_parameters: dict[str, Any] = field(default_factory=dict)
    activated: bool = True  # false skips registration (e.g. dream in rag mode)


_DEPLOYMENT_SPECS: list[_DeploymentSpec] = [
    _DeploymentSpec(
        data_etl_worker,
        "data-etl-worker",
        "apps/memory/src/tree/data/offline_pipeline.py:data_etl_worker",
        TAGS_DATA_OFFLINE,
    ),
    _DeploymentSpec(
        memory_extract_etl_worker,
        "memory-extract-etl-worker",
        "apps/memory/src/tree/memory/pipeline.py:memory_extract_etl_worker",
        TAGS_EXTRACTION,
    ),
    _DeploymentSpec(
        online_pipeline,
        "online-pipeline",
        "apps/memory/src/tree/online.py:online_pipeline",
        TAGS_ONLINE_PIPELINE,
    ),
    _DeploymentSpec(
        offline_pipeline,
        "offline-pipeline",
        "apps/memory/src/tree/offline.py:offline_pipeline",
        TAGS_OFFLINE_PIPELINE,
        cron=app_config.prefect.offline_cron,
        cron_active=app_config.prefect.offline_cron_active,
        schedule_parameters={
            "source_files": ["sources/listen.yaml"],
            "run_clustering": True,
        },
    ),
    _DeploymentSpec(
        dream_consolidation_all_users,
        "dream-consolidation-all-users",
        "apps/memory/src/tree/memory/graph/consolidation/"
        "dream.py:dream_consolidation_all_users",
        ["memory-pipeline", "dream", "consolidation"],
        cron=app_config.dream.cron,
        activated=app_config.memory.mode == "graphrag",
    ),
]
```

The `data-etl-worker` and `memory-extract-etl-worker` deployments are the per-user workers fanned out by the coordinators, while `online-pipeline` and `offline-pipeline` are the end-to-end entrypoints that run data + memory in one go — they are also key at understanding the difference between the two execution models in practice. Note that `data_etl_coordinator` is *not* a deployment of its own: `offline_pipeline` calls it as an inline subflow, and memory indexing is likewise an inline subflow — its own phase of `offline_pipeline`, run after extraction. That's by design — it avoids a useless serialization/deserialization step plus a deployment slot. In this chapter we only exercise the data half (`data-etl-worker`, driven by the coordinator inside `offline-pipeline`); the memory deployments arrive in Chapter 5.

Via the [apps/memory/src/tree/config/default.yaml](../../apps/memory/src/tree/config/default.yaml) config, we can control `runner_global_limit: 6` which defines how many flow runs we can run concurrently at a time. A flow run is an invocation of any of the deployments we defined above. Note that the 5-deployment limit exists only when deploying to Prefect Cloud. As the Prefect engine is open-source, when deploying locally or on a self-managed solution, you don't have it.

![Figure 3.5 The deployments in Prefect's dashboard. Note the offline-pipeline scheduled every day at 03:00 AM UTC](assets/3_3_1_prefect_deployments.png)

Locally, these deployments are served by the `prefect-worker` container started by `make local-start` (see [Local setup](../../setup/README.md)), and are visible in the local dashboard at http://127.0.0.1:4200/dashboard.

## Prefect Cloud: the pipelines, hosted

To create the Prefect deployments, you first need to create an account and workspace at Prefect Cloud (https://app.prefect.cloud). Similar to the MongoDB setup, we automated most of the process, while you only need to set up a few credentials.

From Prefect, you need to take the `PREFECT_API_URL` and `PREFECT_API_KEY` environment variables and add them to `.env.prod`. Prefect Cloud clones the repository with a `GITHUB_PAT` (a personal access token) env var, which the setup script requires even for a public repository. The official docs for each credential are:

- [Manage workspaces](https://docs.prefect.io/v3/manage/cloud/workspaces) — creating the workspace and reading its `PREFECT_API_URL`.
- [Manage API keys](https://docs.prefect.io/v3/how-to-guides/cloud/manage-api-keys) — generating the `PREFECT_API_KEY`; name it `tree-prefect`.
- [Managing your personal access tokens](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens) — creating the `GITHUB_PAT`; name it `tree-github-pat`.

![Creating the `tree-prefect` API key in Prefect Cloud (user menu → **API Keys**)](assets/3_3_1_prefect_api_key.png)

The Cloud API URL has a different shape from the local one. `.env.example` contains the local default (`http://127.0.0.1:4200/api`), which points at the Docker Prefect server, not Cloud:

```bash
PREFECT_API_URL=https://api.prefect.cloud/api/accounts/<account-id>/workspaces/<workspace-id>
PREFECT_API_KEY=pnu_...
```

Prefect Cloud runs the code it clones from GitHub, not the one on your machine. The setup script picks up the repository from your clone's `origin` remote, which is the fork you created in [Local setup](../../setup/README.md#installation). Check it, and point the `gh` commands to it:

```bash
git remote get-url origin                                      # must print your fork
gh repo set-default <your-username>/building-agentic-systems
```

If you cloned the book's repository directly, run `gh repo fork --remote` first. Your fork becomes `origin`, and the book's repository becomes `upstream`.

From now on, whatever you push to the `main` branch of your fork is what Prefect Cloud runs.

For the `GITHUB_PAT`, either a **classic** PAT with the `repo` scope or a **fine-grained** PAT whose resource owner is the repository owner, with this repository selected and **Contents: Read-only**, works. For a public repository, a fine-grained PAT with **Public repositories (read-only)** access is enough. The setup script probes the token against the GitHub API before doing anything, because an unauthorized token otherwise surfaces as a cryptic `git clone ... exit code 128` deep inside the deployment build. The token is stored as a secret within the Prefect Cloud, so the CI/CD path never needs the PAT itself.

![The fine-grained `tree-github-pat` token with public read-only access](assets/3_3_1_github_pat.png)

Beyond the Prefect and GitHub credentials, the setup script copies the pipelines' runtime configuration out of your environment into Prefect Secret blocks (secrets) or Variables (non-secret config), so the managed workers get them at run time. All of these must hold their production values in `.env.prod` before you run it — the MongoDB group in particular must point at the Atlas cluster, not `localhost`.

Altogether, this is what `.env.prod` needs before the first run:

| Variable | Purpose |
| --- | --- |
| `PREFECT_API_URL` | Your Cloud workspace API URL (not the local `127.0.0.1` default) |
| `PREFECT_API_KEY` | Cloud API key, `pnu_...` |
| `GITHUB_PAT` | Read access to clone your fork |
| `MONGO_SCHEME`, `MONGO_HOST`, `MONGO_PORT` | The Atlas cluster from [Deploying MongoDB](02_deploying_mongodb.md) |
| `MONGO_INITDB_ROOT_USERNAME`, `MONGO_INITDB_ROOT_PASSWORD`, `MONGO_INITDB_DATABASE` | Database credentials + database name |
| `GOOGLE_API_KEY`, `VOYAGE_API_KEY` | LLM + embedding models |
| `BRIGHTDATA_API_KEY`, `BRIGHTDATA_UNLOCKER_ZONE`, `BRIGHTDATA_SERP_ZONE` | Crawling and scraping |
| `OPIK_API_KEY`, `OPIK_WORKSPACE`, `OPIK_PROJECT_NAME` | Observability |

Now, by running the [apps/memory/deploy/prefect_pipelines_setup.py](../../apps/memory/deploy/prefect_pipelines_setup.py) script, we can create, update, or tear down a Prefect work pool containing all our deployments registered within `_DEPLOYMENT_SPECS` (from [apps/memory/src/tree/orchestrator.py](../../apps/memory/src/tree/orchestrator.py)). The pool is a **managed** one, meaning Prefect hosts the workers, so flow runs execute without a self-hosted `serve` process of our own (the tradeoffs are in [docs/notes/prefect-execution-topologies.md](../../docs/notes/prefect-execution-topologies.md)).

Before running the script, we must ensure that we have a user within our database by running the `make memory-signup` command. Additionally, through the `GROUPS` argument, we control whether we spin up only the data deployments, only the memory deployments, or all of them. At the moment we aim to deploy just the data pipelines.

Create the user:

```bash
make memory-signup USER_IDENTIFIER=pauliusztin@decodingai.com
```

Deploy the data pipelines:

```bash
make memory-deploy-prefect-setup-up GROUPS=data
```

Replace `pauliusztin@decodingai.com` with **your own email**. When we deploy the MCP server to FastMCP Gateway (formerly Prefect Horizon) with authentication on, every request is identified by the email of the FastMCP Gateway account that sent it, so a user signed up under any other identifier (a handle like `paul`, or someone else's email) is never found and every tool call answers `configuration_error`.

Outputs:

```
Saved Secret block tree-github-pat (GitHub PAT)
Seeded 14 runtime config store(s).
Created prefect:managed work pool 'tree-managed'.
Upserted limit 'voyage-embeddings' (2000 RPM).
Deploying the code of https://github.com/<your-username>/building-agentic-systems.git @ main
Deployed data-etl-worker to tree-managed
Deployed online-pipeline to tree-managed
Deployed offline-pipeline to tree-managed
Deployed 3 pipeline(s) to tree-managed.
```

`GROUPS=data` selects `data-etl-worker` plus the two end-to-end pipelines — `online-pipeline` and `offline-pipeline` carry BOTH the data and the memory identity tag, so they belong to BOTH groups (a `...-down GROUPS=data` deletes them too, and the next `...-up` puts them back). Unset `GROUPS` deploys all 4 core deployments: `data-etl-worker`, `memory-extract-etl-worker`, `online-pipeline`, `offline-pipeline`.

After running the setup-up command, you should see within your Prefect Cloud dashboard a setup similar to this:

![The `data-etl-worker`, `offline-pipeline`, and `online-pipeline` deployments in Prefect Cloud after `setup-up GROUPS=data`](assets/3_3_1_prefect_cloud.png)

To apply later changes to the deployments, run:

```bash
make memory-deploy-prefect-setup-update GROUPS=data
```

To delete them, see [Teardown](#teardown).

**Check:** verify the user and the deployments exist:

Print the current user (id, identifier, name):

```bash
make memory-whoami
```

Print the work pool and the deployments bound to it:

```bash
make memory-deploy-prefect-setup-status
```

The status command must list the `tree-managed` work pool with each deployment bound to it. A missing deployment means `setup-up` didn't finish.

<details>
<summary><strong>Prefect Cloud gotchas</strong></summary>

**The free tier allows one work pool per workspace.** The script reads before creating precisely because the create endpoint enforces that limit *before* the duplicate check, returning a 403 rather than a swallowable 409. If the workspace already has a pool from another project, `up` cannot add `tree-managed` — delete the other pool or use a fresh workspace.

**Empty env vars are seeded blank, with only a warning.** The script logs `Env <VAR> is empty; seeding <store> blank` and carries on, so `up` reports success and the gap surfaces much later as a managed run that can't authenticate. Scan the `up` output for `WARNING` lines before trusting it.

**Never run `make memory-serve-workflows` against the Cloud workspace.** Local serve and `up` register the same deployment names and clobber each other. A clobbered deployment shows as `work_pool=<none — clobbered, re-run up>` in `status`; re-run `up` or `...-update` to restore it. Local serve belongs against the local Prefect server from `make local-start`.

**Deployments track the `main` branch by default.** `--git-ref` (or `GIT_REF`) pins them to a branch or commit instead. Branch tracking means merges go live without a re-deploy, which is usually what you want, but it also means a bad merge reaches the managed workers immediately.

**`down` does not remove blocks or variables.** It deletes the deployments and, when unscoped, the work pool, then logs a reminder to delete `tree-github-pat` and the `tree-*` blocks and variables in the Prefect UI by hand.

**`up` is idempotent**, so re-running it after adding a missing key re-seeds the stores.

</details>

## Running the backfill in the cloud

The last step is to run the backfill within the cloud environment. If everything is set up correctly, just by pointing to the `.env.prod` file instead of the local `.env`, we can continue executing the exact same commands, as they will automatically switch from the local Docker setup to the cloud one:

```bash
make memory-run-data-pipeline SOURCE_FILE="sources/backfill.yaml"
```

After the flow successfully completes, within Prefect Cloud's flow tab, you should see something similar to the image below:

![The backfill in Prefect Cloud: one `offline-pipeline` run hosts the `data-etl-coordinator` subflow, which dispatches five `data-etl-worker` runs (`shards=5 succeeded=5`)](assets/3_3_1_prefect_backfill.png)

**Check:** confirm the backfill actually landed in the cloud database:

```bash
make memory-check-db  # lists databases + collection counts
```

Outputs:

```text
Checking MongoDB connectivity: mongodb+srv://tree.bxu1mim.mongodb.net (user=tree)
Ping OK.
Databases: tree, admin, local
  tree.documents: 10226 docs
  ...
  tree.sessions: 1 docs
  tree.users: 1 docs
```

A non-zero `users` and `documents` count means the user was successfully created and the pipelines wrote to Atlas, not to your local Docker instance.

To sum up, to deploy the whole stack and run the backfill, you need to run the following 5 commands, in this order:

1. Switch to production:

    ```bash
    make env-prod
    ```

2. Create the Atlas cluster:

    ```bash
    make memory-atlas-up
    ```

3. Create your user, with your own FastMCP Gateway account email:

    ```bash
    make memory-signup USER_IDENTIFIER=pauliusztin@decodingai.com
    ```

4. Deploy the data pipelines:

    ```bash
    make memory-deploy-prefect-setup-up GROUPS=data
    ```

5. Run the backfill:

    ```bash
    make memory-run-data-pipeline SOURCE_FILE="sources/backfill.yaml"
    ```

## Continuous deployment

[.github/workflows/cd.yml](../../.github/workflows/cd.yml) keeps the Prefect Cloud deployments in sync with `main`: on every push, after CI passes, it runs the same script as `make memory-deploy-prefect`, which updates the deployment definitions pinned to that commit. GitHub disables workflows on new forks, so first enable them from your fork's **Actions** tab. The workflow needs only the Prefect Cloud credentials, added once as GitHub repository secrets:

```bash
gh secret set PREFECT_API_URL --body "https://api.prefect.cloud/api/accounts/<account-id>/workspaces/<workspace-id>"
gh secret set PREFECT_API_KEY --body "pnu_..."
```

To apply them manually from your machine, run `make memory-deploy-prefect` on `make env-prod`.

## Teardown

To delete the data deployments from Prefect Cloud, run the command below. Without `GROUPS`, it deletes every deployment and the work pool. Your data stays in Atlas.

```bash
make memory-deploy-prefect-setup-down GROUPS=data
```

## Next steps

To build the memory, continue with [Setting up the memory pipeline](../ch05/01_setup_memory_pipeline.md).
