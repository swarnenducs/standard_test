# Ontology Gap Finder (Microsoft Fabric)

A small app that takes a natural-language prompt, tries to generate Microsoft Fabric
T-SQL using **only** what `ontology.yml` documents, and then validates the result
with a second LLM call. Its purpose is to find **gaps in the ontology**. When SQL
can't be generated, or can only be generated in part, the UI shows what is
missing and what to add to the ontology to fix it.

Validation is an LLM review plus a static `sqlglot` parse; nothing runs against
Fabric during a run. When a result is SUCCESS or PARTIAL you can choose
**Execute in Fabric** to run its SQL. Execution is read-only: only one SELECT
statement is allowed, and rows are capped at `FABRIC_MAX_ROWS`.

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows  (Linux/macOS: source .venv/bin/activate)
pip install -r requirements.txt
copy .env.example .env          # then fill in your LLM settings
python main.py                  # opens http://127.0.0.1:7860
```

Requires Python 3.11 or later.

## Configuration (`.env`)

Setting names match the Fabric-Flow-Platform app (`AZURE_OPENAI_*`, `FABRIC_*`,
`LOG_LEVEL`), so both apps can share one Azure configuration. The full list,
with comments, is in `.env.example`.

| Setting | Meaning |
|---|---|
| `LLM_PROVIDER` | `auto` (default: Azure when `AZURE_OPENAI_ENDPOINT` is set), `azure_openai` or `openai` |
| `AZURE_OPENAI_ENDPOINT` | A Foundry v1 endpoint (`.../openai/v1`) or a classic one (`https://<res>.openai.azure.com`) |
| `AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_API_VERSION` | Key and API version (the version is used only by classic endpoints) |
| `AZURE_OPENAI_DEPLOYMENT` / `AZURE_OPENAI_CHAT_DEPLOYMENT_NAME` | The model deployment. The chat name is used when the deployment is empty. |
| `AZURE_OPENAI_USE_AZ_LOGIN`, `AZURE_OPENAI_PREFER_CLI_CREDENTIAL` | `true` uses `az login` or managed identity instead of the key |
| `AZURE_OPENAI_DEPLOYMENT_GENERATOR` / `_VALIDATOR` | Optional different deployment for each LLM call |
| `OPENAI_API_KEY` / `LLM_API_KEY`, `OPENAI_MODEL` / `LLM_CHAT_MODEL` | OpenAI (not Azure) |
| `LLM_TEMPERATURE`, `LLM_TIMEOUT_S`, `LLM_MAX_RETRIES` | Shared by both calls. Temperature is limited to 0.0-0.3. |
| `FABRIC_SQL_SERVER`, `FABRIC_SQL_DATABASE` (or `FABRIC_ODBC_DSN`) | Fabric SQL endpoint used by Execute in Fabric |
| `FABRIC_ODBC_DRIVER` | Default `ODBC Driver 18 for SQL Server` |
| `FABRIC_PREFER_CLI_CREDENTIAL` | `true` locally (`az login`). `false` on Azure (managed identity). |
| `FABRIC_DRY_RUN` | `true` returns a sample row without connecting |
| `FABRIC_MAX_ROWS` | Rows fetched and shown for each execution (default 100) |
| `FABRIC_LOGIN_TIMEOUT_SECONDS`, `FABRIC_QUERY_TIMEOUT_SECONDS`, `FABRIC_MAX_RETRIES`, `FABRIC_RETRY_BACKOFF_SECONDS` | Connection behaviour. Transient errors are retried. |
| `ONTOLOGY_DIR`, `PROMPTS_FILE`, `RESULTS_DIR` | Data locations |
| `MAX_CONCURRENCY` | Prompts run in parallel within one batch (default 1, which means sequential) |
| `UI_CONCURRENCY_LIMIT` | Batches (users) that can run at the same time (default 4). Others queue. |
| `LOG_LEVEL` | `INFO` by default |
| `LANGSMITH_TRACING` | Set to `true` and add `LANGSMITH_API_KEY` to trace runs in LangSmith |

Token usage per call is logged and shown with each result. The UI starts
without LLM credentials; the error appears when you click **Send**.

## How it works

```
load_ontology -> generate_sql -> syntax_check -> validate_sql -> finalize -> END
```

1. **load_ontology** gets the active ontology and renders it as compact text:
   entities, columns, relationships with join keys, metrics, views,
   procedures, rules and synonyms. The result is cached and re-parsed only
   when the active version changes.
2. **generate_sql** is LLM call 1 and returns `SQLGeneration`
   (`can_generate` yes, partial or no; `sql`; `missing_concepts`; and so on).
3. **syntax_check** runs `sqlglot` (dialect `tsql`), plus a check that every
   table and column in the SQL exists in the ontology.
4. **validate_sql** is LLM call 2. It always runs, even when call 1 produced
   no SQL, and returns `SQLValidation` with a verdict, a list of `Gap`s and a
   **confidence** score (0-100). The score is how sure the validator is that
   the SQL is correct, runs on Fabric and uses only documented objects. It is
   shown for SUCCESS and PARTIAL results, and set to 0 for GAP and ERROR.
5. **finalize** derives the status:

| Condition | Status |
|---|---|
| Run exception, verdict `INVALID`, or any undocumented table or column | `ERROR` |
| Verdict `NOT_GENERATED` or generator `no` | `GAP` |
| Verdict `VALID_WITH_GAPS` or generator `partial` | `PARTIAL` |
| Verdict `VALID` and syntax OK | `SUCCESS` |
| Verdict `VALID` but syntax error | `ERROR` |

Code map: `app/ontology.py` (load, validate, render, versioning, diff),
`app/sql_check.py` (static checks), `app/prompts.py` (both prompts),
`app/graph.py` (LangGraph), `app/runner.py` (batch, export, aggregates),
`app/fabric.py` (read-only Fabric execution), `app/ui.py` (Gradio),
`app/theme.py` (look and feel).

## Using the UI

**Run prompts.** Tick prompts in the left sidebar, or **Select all**, and click
**Send**. You can also type your own question in the box under the chat; it is
sent together with any ticked prompts. Each prompt appears in the chat and its
reply shows:
- a status badge (SUCCESS, PARTIAL, GAP or ERROR)
- the confidence (SUCCESS and PARTIAL only)
- the summary
- the generated SQL
- each gap, with its suggested ontology change as YAML

**Results table and details** (under the chat) lists the latest run. Click a
row to see the syntax check, the verdict, assumptions, any hallucinated objects
and the gaps table.

**Execute in Fabric.** Every SUCCESS or PARTIAL result is added to the "SQL to
execute in Fabric" dropdown. Choose one and click **Execute in Fabric**. The
first rows appear in the chat, and up to `FABRIC_MAX_ROWS` rows appear in the
table below the chat. Only one read-only SELECT (CTEs allowed) is executed.
`INSERT`, `UPDATE`, `DELETE`, `MERGE`, DDL, `SELECT INTO`, `EXEC` and multiple
statements are refused before connecting. Execution needs:
- ODBC Driver 18 for SQL Server (the startup scripts install it)
- an Entra ID identity with access to the Fabric workspace:
  - locally: run `az login`, with `FABRIC_PREFER_CLI_CREDENTIAL=true`
  - on Azure: the web app's managed identity, with `FABRIC_PREFER_CLI_CREDENTIAL=false`

**Export CSV + JSON** writes and downloads `<timestamp>_gaps.csv` (one row per
gap) and `<timestamp>.json` (full results). Every run is also saved to
`data/results/<timestamp>.json` automatically.

**Ontology.** Upload a `.yml` or `.yaml` file. The app checks the structure
before activating it:
- the root key `ontology:` exists
- `name`, `version`, `entities`, `relationships` and `metrics` are present
- every entity has `name`, `table_name` and `attributes[].column`
- every relationship has a join condition and refers to defined entities

An invalid file is rejected and the active ontology stays as it was. A valid
file is saved as `ontology_<timestamp>.yml` and activated. The app then shows
which entities, columns, relationships and metrics were added or removed. The
next run uses it straight away, with no restart. Use the dropdown to switch
back to any earlier version.

**Gap summary.** Shows gap counts by type and the missing concepts ranked by
how many prompts they affect. The top rows are the ontology additions that
would unblock the most prompts.

## Reading the gap output

| gap_type | Meaning | Typical fix |
|---|---|---|
| `OUT_OF_DOMAIN` | The subject area isn't covered at all (for example, application monitoring in a pricing ontology) | Add new entities, or accept that it's out of scope |
| `MISSING_ENTITY` | In the domain, but no table represents the concept | Add an `entities:` entry |
| `MISSING_ATTRIBUTE` | The entity exists but the column isn't documented | Add to `attributes:` |
| `MISSING_RELATIONSHIP` | Both entities exist but no join is documented | Add to `relationships:` with `join_condition` |
| `MISSING_METRIC` | No formula is documented for the measure | Add to `metrics:` |
| `MISSING_SYNONYM_OR_DEFINITION` | The data probably exists, but the business term isn't mapped | Add `synonyms:` or a definition |
| `AMBIGUOUS_MAPPING` | Several documented mappings fit | Add to `ambiguity_resolution:` |

`severity: blocking` means the core need cannot be answered. `degrading` means
the answer is partial or less precise. `suggested_ontology_change` is a YAML
snippet in the ontology's own format. Placeholders such as `<TO_CONFIRM>` mark
physical names that the data team must supply.

The 22 sample prompts in `data/prompts.json` describe observability and ML-ops
capabilities. The supplied ontology covers agreements, claims and pricing, so
most of these prompts should come back as `GAP` with `OUT_OF_DOMAIN` or
`MISSING_ENTITY`. That is the expected result.

## One app, many users

The app runs as **one shared web app**: everyone who opens the URL gets the same UI.

- **Shared:** the active ontology and its versions. An upload or version switch
  applies to every user, and each page load shows the version that is active now.
- **Per user:** results, the detail panel, exports and the Gap summary. Each
  browser session sees only its own runs. Every run is also saved to
  `RESULTS_DIR` with a unique file name.
- **Ontology locked per batch:** a run keeps the ontology that was active
  when it started. If a colleague uploads a new version mid-run, your batch is
  not affected; the version used is shown in the run message.
- **Running at the same time:** up to `UI_CONCURRENCY_LIMIT` batches run in
  parallel; further runs wait in a queue with a progress indicator.

## Run on a Windows machine (`startup.ps1`)

Use this on an Azure VM, an on-prem server or your own machine:

```powershell
.\startup.ps1                          # creates .venv, installs, serves on 0.0.0.0:8000
.\startup.ps1 -Port 8000 -OpenFirewall # also opens the firewall port (run as Administrator)
.\startup.ps1 -DataDir D:\gapfinder    # keep ontology versions and results outside the app folder
.\startup.ps1 -LocalOnly               # only this machine can open the UI
.\startup.ps1 -SkipOdbc                # do not check / install the ODBC driver
```

`startup.ps1` installs **ODBC Driver 18 for SQL Server** when it is missing,
using the same silent MSI install as Fabric-Flow-Platform. This needs an
Administrator shell the first time. Without the driver the UI still works, but
Execute in Fabric reports that the driver is missing. For Execute in Fabric
locally, also install the Azure CLI and run `az login` once.

The team opens `http://<machine-name>:8000`. If you are blocked by the execution
policy, use `powershell -ExecutionPolicy Bypass -File .\startup.ps1`. Azure App
Service runs Python only on Linux, so use `startup.sh` there (next section).

## Deploy to Azure App Service (Linux)

`startup.sh` is the App Service startup command. It does five things:
- installs **ODBC Driver 18 for SQL Server** (`msodbcsql18`) from Microsoft's
  package repository for the container's Debian or Ubuntu version. It is
  skipped when the driver is already present. If it fails, only Execute in
  Fabric is affected.
- activates the environment that the deployment build creates (`antenv`)
- keeps ontology versions and results under `/home/data`, which survives redeploys
- starts the UI on `0.0.0.0:$PORT`
- makes the UI reachable by the team at `https://<app-name>.azurewebsites.net`

**1. Create the app** (once). Use Azure CLI in PowerShell, replacing the names:

```powershell
$RG="rg-ontology-gap"; $PLAN="plan-ontology-gap"; $APP="ontology-gap-finder-<unique>"
az group create -n $RG -l eastus
az appservice plan create -n $PLAN -g $RG --sku B1 --is-linux
az webapp create -n $APP -g $RG -p $PLAN --runtime "PYTHON:3.12" --startup-file "bash startup.sh"
az webapp config set -n $APP -g $RG --always-on true
```

**2. App settings.** These replace `.env`; never deploy a `.env` file.
`azure-webapp-settings.json` holds this app's settings with the same names and
values as Fabric-Flow-Platform. That covers the Azure OpenAI Foundry endpoint
and deployment, and the Fabric server, database and timeouts. The app's own
settings are added: temperature, data folders under `/home/data`, and the build
flag. The file contains the API key, so it is in `.gitignore`.
`azure-webapp-settings.example.json` is the same file with a placeholder key,
safe to share. Apply it with:

```powershell
az webapp config appsettings set -n $APP -g $RG --settings "@azure-webapp-settings.json"
```

To keep the key out of plain settings, use a Key Vault reference instead:
`AZURE_OPENAI_API_KEY="@Microsoft.KeyVault(SecretUri=https://<vault>.vault.azure.net/secrets/<name>/)"`.

For Execute in Fabric on Azure, give the web app an identity that Fabric accepts:

```powershell
az webapp identity assign -n $APP -g $RG
```

Then add that managed identity to the Fabric workspace (Workspace → Manage
access) with at least the Viewer role, or grant it access to the SQL endpoint.
`FABRIC_PREFER_CLI_CREDENTIAL=false` is already set in the settings file.

**3. Package and deploy.** Run this from the `ontology-gap-finder` folder. It
leaves out `.venv`, `.env` and local data, and Windows `tar` writes the
Linux-safe paths App Service needs.

```powershell
tar -a -c -f deploy.zip --exclude=__pycache__ app data/prompts.json ontology.yml main.py requirements.txt startup.sh
az webapp deploy -n $APP -g $RG --src-path deploy.zip --type zip
```

**4. Open it** at `https://<app-name>.azurewebsites.net`. If it fails to
start, check the logs with `az webapp log tail -n $APP -g $RG`.

**5. Restrict access** (recommended, because the app has no login of its own).
Go to App Service → Authentication → Add identity provider → Microsoft, and
choose "Require authentication". Then only people in your Entra ID tenant can
open the UI. Limit it further to the data team with an Entra group on the app
registration.

Notes:
- Keep the plan at **1 instance**. Each instance caches the active ontology in
  memory, so an upload on one instance is not seen by another until it restarts.
- Uploaded ontology versions and run results live in `/home/data/ontology` and
  `/home/data/results`, so they survive restarts and redeploys. On first start,
  the bundled `ontology.yml` becomes the first version.
- To redeploy after a code change, repeat step 3. Uploaded ontologies are kept.
- Running locally is unchanged: `python main.py` still serves on `127.0.0.1:7860`.

## Tests

```bash
python -m pytest -q
```

The tests cover the ontology loader, rendering, status mapping, graph runs with
fake LLM outputs (success, partial, gap and hallucinated column), upload
rejection, version switching, export, confidence, the read-only execution
guard, ODBC driver selection and the shared setting names. No test calls a
real LLM or connects to Fabric.

## Ontology source

`ontology.yml` is the YAML block extracted from
`src/ontology/Fabric_Gold_Layer_Enterprise_Ontology (1) (1).md`. On first launch
it is copied into `data/ontology/` as the first version.

## Not in v1

- Executing anything other than a single read-only SELECT
- Authentication
- Chat memory
- Editing the ontology automatically from suggestions

There is a marked TODO in `app/graph.py` for an optional step that regenerates
the SQL once using the validator's feedback.
