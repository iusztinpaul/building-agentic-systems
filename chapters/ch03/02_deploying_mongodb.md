# Deploying MongoDB

This is the guide used to deploy the MongoDB database to MongoDB Atlas from Chapter 3, section `3.2 Deploying the database to MongoDB Atlas` of the book.

## Managing environment variables

When working only locally, it's easy to keep all your environment variables in a single `.env` file. But as you keep adding environments, such as a staging or production one, you want to easily switch between the MongoDB, Prefect, or other credentials specific to that environment without manually overriding the `.env` file or commenting out what you don't need. That is cumbersome, not very secure, and you can easily introduce bugs by mixing credentials from different environments. The process became even more important when we started using coding agents for all our projects.

Thus, what we want is a single command that easily switches between environments, and a different environment file for each one. This allows us or the coding agent to easily experiment across local, staging, or production.

In our use case, we created a couple of Make commands that switch between environments:

Switch to the local environment:

```bash
make env-local
```

Switch to production:

```bash
make env-prod
```

Print the active environment:

```bash
make env-status
```

These switch between two files: `.env` and `.env.prod`. Both follow the interface defined in `.env.example` and are easily extensible to a staging environment.

The Make commands simply update a local `.env.target` file with the enum `local` or `prod`. Then, whenever we run a Make command, based on the state from the `.env.target` file, we load either `.env` or `.env.prod`.

Because we want this to work outside Make commands as well, we also leverage `direnv`, a small program that executes the code from `.envrc`. Our `.envrc` contains a `watch_file .env.target` command, so every time `.env.target` changes, `direnv` reloads the environment variables from either `.env` or `.env.prod`, based on the latest state from `.env.target`. Thus, whenever we change the state, all future terminal commands get injected with the environment variables of the currently active environment.

Using this strategy ensures that our code is modularized enough to easily switch environments, which means we can inject the same variables from different setups, such as our CI/CD pipelines or the Prefect Cloud deployment.

**Check:** confirm the right environment is active before deploying:

```bash
make env-status  # must print: "Env target: prod (.env.prod)"
```

If it prints `local`, every command that follows in this section runs against your local Docker stack instead of the cloud deployment. Run `make env-prod` to fix.

## MongoDB Atlas: the warehouse, managed

To deploy a MongoDB cluster to MongoDB Atlas, we created a Python script at [apps/memory/deploy/atlas_cluster.py](../../apps/memory/deploy/atlas_cluster.py), callable via a couple of Make commands that allow us to easily create, update, or destroy the cluster. Run them only after you set up the credentials below.

Create the cluster:

```bash
make memory-atlas-up
```

Update its specifications:

```bash
make memory-atlas-update
```

Print its state and connection strings:

```bash
make memory-atlas-status
```

To delete it, see [Teardown](#teardown).

Within the [apps/memory/deploy/atlas_cluster.py](../../apps/memory/deploy/atlas_cluster.py) script, to keep it simple, we avoided using infrastructure-as-code tools such as Terraform or Pulumi. Thus, we used Atlas's API via vanilla Python scripting to interface with the cluster. For ad-hoc, interactive work, the official [MongoDB Atlas CLI](https://www.mongodb.com/docs/atlas/cli/current/) is handier (e.g. `atlas clusters list`), but it authenticates separately through `atlas auth login`.

To make this work, you first have to create an account on Atlas via MongoDB's main page (https://www.mongodb.com/), where they provide their M0 free tier with 512 MB of storage.

Next, the only manual steps you need to perform are to get the right credentials. To do so, you need to go to MongoDB's Atlas dashboard, create a project, then a service account, and ultimately add your IP to the allowed list. Each of these steps is documented officially by MongoDB:

1. [Manage projects](https://www.mongodb.com/docs/atlas/tutorial/manage-projects/) — create a project named `Tree` (or whatever you pass through `--project`). The script looks the project up by name and never creates one, so `make memory-atlas-up` fails without it.

    ![Creating the `Tree` project](assets/3_2_3_atlas_project.png)

2. [Service accounts overview](https://www.mongodb.com/docs/atlas/api/service-accounts-overview/) — Organization → **Identity & Access** → **Applications** → **Add new** → **Service Account**. Name it `tree-atlas` and copy the client ID and secret; the secret is shown exactly once. This form only grants organization roles, so grant the project role next.

    ![Creating the `tree-atlas` service account](assets/3_2_3_atlas_service_account.png)

3. Project → **Project Identity & Access** → **Invite to Project**: search for the service account by its client ID (its name doesn't match) and give it Project Owner, or the three narrower roles the script actually uses: Cluster Manager, Database Access Admin, and Network Access Manager. Without it, `atlas-up` fails with `401 NOT_IN_GROUP`.

    ![Granting `tree-atlas` Project Owner from the project's Invite to Project dialog](assets/3_2_3_atlas_service_account_project_owner.png)

4. [Configure IP access list entries](https://www.mongodb.com/docs/atlas/security/ip-access-list/) — add your IP to the **service account's API access list**. This is not the same list as the project IP access list that `atlas-up` manages. Instead it's used by the Admin API to manipulate the resources. Add the IP your terminal exits from, `curl -s https://checkip.amazonaws.com`; the console's "Use current IP" picks your browser's, which differs behind a VPN or proxy and ends in `403 IP_ADDRESS_NOT_ON_ACCESS_LIST`.

    ![Adding your terminal's IP to the service account's API access list](assets/3_2_3_atlas_api_access_list.png)

Next, you need to put the client ID and secret into `.env.prod` as the `MDB_MCP_API_CLIENT_ID` and `MDB_MCP_API_CLIENT_SECRET` env vars, which will be used by the script to create everything else. Note that even though we have `_MCP_` in the name, we don't use any MCP here. It's a constraint that comes from MongoDB, as they also provide an MCP server to interact with the cluster that requires these names, which we initially used as inspiration to create the script. So, even though you don't need their MCP server, if you install it, it will work.

Before you run the script, you also need to set up, only in your `.env.prod` file, the `MONGO_INITDB_ROOT_USERNAME` and `MONGO_INITDB_ROOT_PASSWORD` env vars, which the script will use to automatically create your admin user. To generate the password, you can run `make generate-password`, which emits only URL-safe characters.

Altogether, this is what `.env.prod` needs before the first run (start from `cp .env.example .env.prod` on a fresh clone):

| Variable | Purpose |
| --- | --- |
| `MDB_MCP_API_CLIENT_ID` | Service-account client ID |
| `MDB_MCP_API_CLIENT_SECRET` | Service-account secret |
| `MONGO_INITDB_ROOT_USERNAME` | Seed database user created on the cluster |
| `MONGO_INITDB_ROOT_PASSWORD` | Its password — generate with `make generate-password` |
| `MONGO_SCHEME=mongodb+srv` | Required to reach Atlas (TLS implied) |
| `MONGO_HOST` | The cluster hostname — unknown until the cluster is up, so leave it empty for now |
| `MONGO_CONNECTION_STRING` | Comment out the local line and uncomment the `mongodb+srv` one below it |
| `ATLAS_ACCESS_CIDRS` | Your terminal's IP as `<ip>/32` (`curl -s https://checkip.amazonaws.com`), so `make memory-*` commands reach the cluster from your machine |

If `.envrc` has never been approved, run `direnv allow` once.

Now, let's run the script that will create the M0 cluster, seed the database user (the same `MONGO_INITDB_ROOT_USERNAME` / `MONGO_INITDB_ROOT_PASSWORD`), and open network access to Prefect Cloud:

```bash
make env-prod
make memory-atlas-up
```

Outputs:

```
Creating cluster tree (Free/GCP/WESTERN_EUROPE)...
Cluster tree state=CREATING
Cluster tree state=IDLE
mongodb+srv://tree.bxu1mim.mongodb.net
```

This is how the cluster looks in MongoDB:

![The `tree` cluster in the Atlas console](assets/3_2_3_atlas_cluster.png)

And the expected list of accepted IP addresses (Prefect's + your local one):

![The project IP access list after `atlas-up`: the six Prefect egress IPs plus your `ATLAS_ACCESS_CIDRS` entry (blurred)](assets/3_2_3_atlas_ip_access_list.png)

You can also customize your cluster via `ATLAS_ARGS`:

```bash
make memory-atlas-up ATLAS_ARGS="--cluster tree-staging --tier M10 --provider AWS --region US_EAST_1"
```

Ultimately, after the cluster is up, you need to take the MongoDB host name from the up command and add it as the `MONGO_HOST` environment variable in `.env.prod`. Atlas assigns that hostname at creation time — `tree.bxu1mim.mongodb.net`, where `tree` is the cluster name and `bxu1mim` is a random identifier you don't choose — which is why it can't be filled in ahead of time. Nothing writes it back to `.env.prod`; this step is manual by design, so the script never mutates your secrets file.

Strip the scheme before pasting. The Atlas API returns the connection string with the `mongodb+srv://` prefix, but the app prepends the scheme itself, so `MONGO_HOST` takes the bare host:

```bash
MONGO_SCHEME=mongodb+srv
MONGO_HOST=tree.bxu1mim.mongodb.net      # NOT mongodb+srv://tree.bxu1mim.mongodb.net
```

**Check:** verify the cluster is up and reachable before moving on:

The cluster must show `state=IDLE`, along with its connection strings:

```bash
make memory-atlas-status
```

Connect with your `.env.prod` credentials:

```bash
make memory-check-db
```

`state=IDLE` means the cluster is provisioned and healthy (`CREATING` means Atlas is still working). A passing `check-db` proves the `MONGO_HOST` and credentials in `.env.prod` are correct by actually connecting.

As with the local setup, you can use MongoDB Compass GUI or mongosh CLI to look around the database by using the connection string from the `make memory-atlas-status` command. The Atlas console's **Data Explorer** (**Browse Collections** on the cluster) needs no connection string at all.

![The `tree` database in the Atlas Data Explorer, here after the backfill from Deploying Prefect](assets/3_2_3_atlas_data_explorer.png)

**Final step: check for the `sample_mflix` database.** The Atlas console offers to load MongoDB's sample datasets (the **Load sample dataset** banner above). Skip it: `sample_mflix` alone takes about 128 MB on disk, a quarter of M0's 512 MB cap, and pushes a full backfill over the cap. List the databases:

```bash
set -a && . ./.env.prod && set +a
mongosh "$MONGO_CONNECTION_STRING" --quiet --eval 'db.adminCommand({listDatabases: 1, nameOnly: true}).databases.map(d => d.name)'
```

If `sample_mflix` shows up, drop it from the Atlas console (**Data Explorer** → `sample_mflix` → **Drop Database**). The seeded user only has `readWriteAnyDatabase`, so `dropDatabase` from mongosh is refused.

<details>
<summary><strong>MongoDB Atlas gotchas</strong></summary>

**Missing seed-user variables are skipped silently.** The script only creates the database user when *both* `MONGO_INITDB_ROOT_USERNAME` and `MONGO_INITDB_ROOT_PASSWORD` are set, with no warning otherwise. The cluster reaches IDLE and prints a connection string, and the missing user surfaces much later as an auth failure. Catch it with `make memory-check-db`.

**Rotating the database password is not idempotent.** The user-creation call treats HTTP 409 as success, so changing `MONGO_INITDB_ROOT_PASSWORD` and re-running `atlas-up` leaves the Atlas user on the old password, silently. Rotate in the Atlas UI, then update `.env.prod`. Locally, `MONGO_INITDB_ROOT_*` only apply on the first init of an empty data directory.

**The project access list holds Prefect's managed egress IPs plus `ATLAS_ACCESS_CIDRS`.** Prefect [publishes six static IPs](https://www.prefect.io/docs/v3/how-to-guides/deployment_infra/managed) for its managed work pools, so the script always adds them. Changing networks (new Wi-Fi, VPN) changes your IP: update `ATLAS_ACCESS_CIDRS` and re-run `make memory-atlas-up`, or `make memory-check-db` times out.

**Don't point the test suite at Atlas.** M0 caps the number of Atlas Search (FTS) indexes, so index-creating tests fail with *"The maximum number of FTS indexes has been reached for this instance size"*. Run tests on `make env-local`.

</details>

## Teardown

To delete the cluster, run the command below. It **permanently deletes all its data**, so the script asks you to confirm first.

```bash
make memory-atlas-down
```

## Next steps

To deploy the pipelines, continue with [Deploying Prefect](03_deploying_prefect.md).
