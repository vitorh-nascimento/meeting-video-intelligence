# meeting-intel-portal

A Databricks App powered by [AppKit](https://developers.databricks.com/docs/appkit/v0/), featuring React, TypeScript, and Tailwind CSS.

**Enabled plugins:**
- **Analytics** -- SQL query execution against Databricks SQL Warehouses
- **Genie** -- AI/BI Genie conversational interface for natural language data queries
- **Server** -- Express HTTP server with static file serving and Vite dev mode

## Prerequisites

- Node.js v22+ and npm
- Databricks CLI (for deployment)
- Access to a Databricks workspace

## Databricks Authentication

### Local Development

For local development, configure your environment variables by creating a `.env` file:

```bash
cp .env.example .env
```

Edit `.env` and set the environment variables you need:

```env
DATABRICKS_HOST=https://your-workspace.cloud.databricks.com
DATABRICKS_APP_PORT=8000
# ... other environment variables, depending on the plugins you use
```

### CLI Authentication

The Databricks CLI requires authentication to deploy and manage apps. Configure authentication using one of these methods:

#### OAuth U2M

Interactive browser-based authentication with short-lived tokens:

```bash
databricks auth login --host https://your-workspace.cloud.databricks.com
```

This will open your browser to complete authentication. The CLI saves credentials to `~/.databrickscfg`.

#### Configuration Profiles

Use multiple profiles for different workspaces:

```ini
[DEFAULT]
host = https://dev-workspace.cloud.databricks.com

[production]
host = https://prod-workspace.cloud.databricks.com
client_id = prod-client-id
client_secret = prod-client-secret
```

Deploy using a specific profile:

```bash
databricks bundle deploy --profile production
```

**Note:** Personal Access Tokens (PATs) are legacy authentication. OAuth is strongly recommended for better security.

## Publicar num workspace de teste

Precisa de Node.js 22 ou mais novo, Databricks CLI 1.3 ou mais novo e um SQL Warehouse. Os comandos são do PowerShell. O warehouse, a pipeline, o Genie e o próprio app consomem recursos do workspace e podem ter custo.

### 1. Preparar os dados

Siga o [`README_DEPLOY.md`](../../databricks/README_DEPLOY.md) até o fim, nesta ordem: bundle de dados, transcrições fictícias, pipeline, avaliação e Genie Space. A página Analytics lê a tabela criada pela avaliação. Anote o `space_id` que o último script mostra.

### 2. Conferir o schema

As consultas em `config/queries/` usam `workspace.dev_vitortesteestudos_meeting_intelligence_poc`. Veja o nome do schema publicado com `databricks bundle summary -t dev --profile <SEU_PERFIL>`, na pasta `databricks/`. Se for diferente, troque nas sete consultas, a partir da pasta deste portal:

```powershell
Get-ChildItem config\queries\*.sql | ForEach-Object { [IO.File]::WriteAllText($_.FullName, [IO.File]::ReadAllText($_.FullName).Replace('workspace.dev_vitortesteestudos_meeting_intelligence_poc', '<CATALOG>.<SCHEMA>')) }
```

Os textos das páginas Analytics e Files continuam mostrando o nome original. Isso não afeta os dados.

### 3. Informar os recursos

Crie `.databricks/bundle/default/variable-overrides.json` com os valores do seu workspace. O git ignora esse arquivo.

```json
{
  "sql_warehouse_id": "<SQL_WAREHOUSE_ID>",
  "files_path": "/Volumes/<CATALOG>/<SCHEMA>/raw_transcripts",
  "files_id": "<CATALOG>.<SCHEMA>.raw_transcripts",
  "genie_space_id": "<GENIE_SPACE_ID>"
}
```

O endereço do workspace vem do perfil do CLI e não fica no `databricks.yml`.

### 4. Publicar

Na pasta deste portal:

```powershell
npm ci
$env:DATABRICKS_CONFIG_PROFILE = '<SEU_PERFIL>'
$env:DATABRICKS_WAREHOUSE_ID = '<SQL_WAREHOUSE_ID>'
databricks apps deploy --profile <SEU_PERFIL>
```

O comando compila, publica, inicia o app e mostra o endereço. As duas variáveis servem para a compilação conferir as consultas no warehouse. Se a primeira publicação falhar com `TABLE_OR_VIEW_NOT_FOUND`, siga para o passo 5 e depois repita este.

### 5. Dar acesso às tabelas

Analytics e Files usam a identidade do app, não a sua. Pegue o `service_principal_client_id`:

```powershell
databricks apps get meeting-intel-portal --profile <SEU_PERFIL>
```

Rode no SQL Editor do workspace, com as crases:

```sql
GRANT USE CATALOG ON CATALOG `<CATALOG>` TO `<SERVICE_PRINCIPAL_CLIENT_ID>`;
GRANT USE SCHEMA, SELECT ON SCHEMA `<CATALOG>`.`<SCHEMA>` TO `<SERVICE_PRINCIPAL_CLIENT_ID>`;
```

Se a publicação tinha falhado, repita o passo 4 agora.

O Genie usa a identidade de quem abriu a página. Essa pessoa precisa de acesso ao Genie Space, ao warehouse e às tabelas.

### 6. Conferir as quatro páginas

Abra o endereço do app, aceite o pedido de autorização e confira:

| Página | O que fazer | Passou se |
|---|---|---|
| Home (`/`) | Abrir | O tutorial aparece e o menu abre as outras páginas |
| Analytics (`/analytics`) | Trocar a categoria e a prioridade | Os números não estão zerados, as tabelas mudam e não há aviso de erro |
| Files (`/files`) | Enviar um `.txt` fictício, abrir e excluir | O arquivo aparece na lista, abre na prévia e some depois de excluído |
| Genie (`/genie`) | Enviar a primeira pergunta sugerida | A resposta chega com dados e com o SQL gerado |

Se algo falhar, veja os registros com `databricks apps logs meeting-intel-portal --profile <SEU_PERFIL>`. Se a publicação reclamar de escopo não permitido, um administrador precisa liberar `genie` e `files` para apps no workspace.

### 7. Parar o app

```powershell
databricks apps stop meeting-intel-portal --profile <SEU_PERFIL>
```

### Escopos do usuário

O `databricks.yml` pede `genie` e `files`. Os nomes antigos, `dashboards.genie` e `files.files`, estão [descontinuados](https://docs.databricks.com/aws/en/dev-tools/databricks-apps/auth), e o AppKit 0.117.1 já usa os novos.

## Getting Started

### Install Dependencies

```bash
npm install
```

### Development

Run the app in development mode with hot reload:

```bash
npm run dev
```

The app will be available at the URL shown in the console output.

### Build

Build both client and server for production:

```bash
npm run build
```

This creates:

- `dist/server.js` - Compiled server bundle
- `client/dist/` - Bundled client assets

### Production

Run the production build:

```bash
npm start
```

## Code Quality

There are a few commands to help you with code quality:

```bash
# Type checking
npm run typecheck

# Linting
npm run lint
npm run lint:fix

# Formatting
npm run format
npm run format:fix
```

## Project Structure

```
* client/          # React frontend
  * src/           # Source code
  * public/        # Static assets
* server/          # Express backend
  * server.ts      # Server entry point
  * routes/        # Routes
* shared/          # Shared types
* config/          # Configuration
  * queries/       # SQL query files
* databricks.yml   # Bundle configuration
* app.yaml         # App configuration
* .env.example     # Environment variables example
```

## Tech Stack

- **Backend**: Node.js, Express
- **Frontend**: React.js, TypeScript, Vite, Tailwind CSS, React Router
- **UI Components**: Radix UI, shadcn/ui
- **Databricks**: AppKit SDK
