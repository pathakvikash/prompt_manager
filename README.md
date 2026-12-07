# Prompt Manager

A command-line application for efficiently creating, organizing, editing, storing, and retrieving prompts with support for categories, tagging, and search functionality.

## Features:

- Create and store prompts
- Organize prompts by categories
- Tag prompts for easy retrieval
- Search functionality
- Edit and delete prompts

## Installation:

```bash
git clone https://github.com/your-username/prompt_manager.git
cd prompt_manager
pip install .
```

## Usage:

```bash
prompt_manager add "My Prompt" "This is the content of my prompt."
prompt_manager add "Welcome Message" "Hello [[name]], welcome!" "Greetings" "personalization" "template"
prompt_manager list
prompt_manager search "content"
prompt_manager --web
```

## CLI Usage:

### `add <name> <content> [category] [tags...]`

Adds a new prompt to the manager. The `category` and `tags` are optional positional arguments.

- `<name>`: A unique name for your prompt (required).
- `<content>`: The actual text of the prompt (required).
- `[category]`: (Optional) A single word or phrase for categorizing the prompt. Defaults to "Uncategorized".
- `[tags...]`: (Optional) One or more space-separated tags to help organize and search for the prompt.

**Examples:**

```bash
prompt_manager add "My First Prompt" "Hello, AI!" "Greetings" "simple" "intro"
prompt_manager add "Marketing Idea" "Generate 5 marketing slogans for a new coffee brand." "Brainstorming"
prompt_manager add "Quick Reply" "Thanks for your message." # No category or tags
```

### `list`

Lists all available prompts, showing their name, category, tags, and a truncated view of their content.

**Example:**

```bash
prompt_manager list
```

### `get <name>`

Retrieves and displays the full content, category, and tags of a specific prompt by its name.

**Example:**

```bash
prompt_manager get "My First Prompt"
```

### `search <query>`

Searches for prompts whose name, content, category, or tags match the provided query (case-insensitive).

**Example:**

```bash
prompt_manager search "coffee"
prompt_manager search "Greetings"
```

### `edit <name> [--content <new_content>] [--category <new_category>] [--tags <new_tags...>]`

Edits an existing prompt. You must specify the prompt's name and at least one of the optional flags to update.

- `<name>`: The name of the prompt to edit (required).
- `--content <new_content>`: (Optional) New content for the prompt.
- `--category <new_category>`: (Optional) New category for the prompt.
- `--tags <new_tags...>`: (Optional) New space-separated tags for the prompt. If provided, replaces all existing tags.

**Examples:**

```bash
prompt_manager edit "My First Prompt" --content "Hello, AI! How are you today?"
prompt_manager edit "Marketing Idea" --category "Marketing" --tags "slogans" "branding"
prompt_manager edit "Quick Reply" --category "Templates" # Only update category
```

### `delete <name>`

Deletes a prompt by its name.

**Example:**

```bash
prompt_manager delete "Quick Reply"
```

## Web UI Usage:

To launch the graphical web interface:

```bash
prompt_manager --web
```

## MCP and Orrery:

Prompt variables are written `[[name]]` (letters, digits, `_`, space, `-`). The MCP server is read-only: it can search, get and render prompts, never change them.

**Any MCP client (stdio):**

```bash
claude mcp add promptmgr -e PROMPT_MANAGER_FILE=/absolute/path/to/prompts.json -- prompt_manager mcp-stdio
```

**Orrery app (HTTP):**

```bash
prompt_manager serve-orrery --port 5055   # listens on 127.0.0.1 only
```

Environment variables (set the values yourself, keep them out of git):

- `PUBLIC_BASE_URL`: the address Orrery reaches this app at (manifest at `/.well-known/orrery-app.json`, MCP at `/mcp`).
- `ORRERY_APP_SECRET`: the per-app secret Orrery shows once at registration (at least 32 characters). Without it every `/mcp` call is refused with 401.
- `ALLOWED_EMAILS`: comma list of emails allowed to use the app. Unset means everyone is denied.
- `ORRERY_APP_ID` (default `promptmgr`): must match the app id in the Orrery registration.
- `PROMPT_MANAGER_FILE`: absolute path of the prompts file (also used by `mcp-stdio`; without it `prompts.json` in the current folder).

The manifest advertises a `suggest` tool (`suggest_prompts`), so Orrery's composer Prompts button can search your prompts and fill their `[[variables]]` through `render_prompt`.

In production this needs a stable public https address (put a reverse proxy in front; the server only binds to localhost). Against a local Orrery dev server, plain `http://localhost:5055` works.

### Deploy on Fly.io

`Dockerfile` and `fly.toml` run the same Flask app under gunicorn with prompts on a volume (`/data/prompts.json`). The app name and `PUBLIC_BASE_URL` in `fly.toml` must match; change both if `promptmgr-orrery` is taken.

```bash
fly launch --no-deploy --copy-config
fly volumes create prompts_data --size 1 --region sin
fly secrets set ALLOWED_EMAILS=you@example.com   # ORRERY_APP_SECRET comes after registering in Orrery
fly deploy
fly ssh sftp shell   # then: put prompts.json /data/prompts.json
curl https://promptmgr-orrery.fly.dev/.well-known/orrery-app.json
```

Register that manifest URL in Orrery Settings, then `fly secrets set ORRERY_APP_SECRET=<secret shown once>`.
