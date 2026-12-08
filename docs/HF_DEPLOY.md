# Deploy the prototype to a Hugging Face Space

This folder is a self-contained Gradio Space. Upload its **contents** (not the
folder itself) to the root of a new Space.

## 1. Create the Space

Web UI:

1. <https://huggingface.co/new-space>
2. SDK: **Gradio**, Python **3.12**, hardware **CPU basic** (free).
3. Visibility: public or private, your choice.

CLI (optional):

```bash
hf auth login
hf repo create studio-core-prototype --repo-type space --space-sdk gradio
```

## 2. Upload the files

Web UI: drag the contents of `studio_v2/` into the Space "Files" tab, or use the
CLI from the repository root:

```bash
hf upload <your-user>/studio-core-prototype studio_v2 . --repo-type space
```

The Space root must contain `app.py`, `requirements.txt`, `README.md`, and the
`studio/` package. `main.py` and `tests/` are optional on the Space but harmless.

## 3. Owner resolution

On a Space, the **Space author is the owner automatically**: the app compares
the OAuth `preferred_username` with `SPACE_AUTHOR_NAME` (set by Hugging Face).
No manual pin is required.

For a shared or organization Space, you can override this explicitly:

1. Space → **Settings** → **Variables and secrets** → New variable
2. Name: `STUDIO_OWNER_SUB`
3. Value: your Hugging Face OIDC `sub`

To find your `sub`: open the Space, log in, submit a demo job, and read the
`Actor` column — it shows `owner:<sub>`. Then add the variable and restart the
Space.

If neither `SPACE_AUTHOR_NAME` nor `STUDIO_OWNER_SUB` is available (for example
when running outside a Space), the **first authenticated login becomes owner**
(TOFU). The UI warns the owner in that case.

Optional variables:

| Variable | Default | Purpose |
|---|---|---|
| `STUDIO_DATA_DIR` | `/tmp/studio_v2` | SQLite, audit log, job logs |
| `STUDIO_MAX_WORKERS` | `2` | Worker threads (1–8) |
| `STUDIO_DEV_OWNER` | off | Local only: treat every caller as owner |

The default data directory is ephemeral on a Space. For persistence, enable
persistent storage and set `STUDIO_DATA_DIR=/data`.

## 4. Test

Open the direct Space URL (`https://<owner>-<space>.hf.space`), not the
`huggingface.co/spaces/...` page, so the OAuth redirect works.

1. Log in as the Space author.
2. Submit a demo job (e.g. 5 s, 5 steps).
3. Watch the table refresh, attach the log, stop a running job.
4. Open the **Audit** tab (owner only), refresh the tail, and click
   **Verify chain**.
5. Open the **System** tab to see the container-aware CPU/RAM limits.

## 5. What to expect

- Only simulated demo jobs run. No shell, no GPU, no Blender, no containers.
- Jobs are stored in SQLite and survive a Space restart only with persistent
  storage.
- Guests see only their own jobs; the owner sees all jobs and the audit tail.
- The Space uses no GPU quota.

## Troubleshooting

- **OAuth login loop:** use the direct `*.hf.space` URL and make sure
  `hf_oauth: true` is in `README.md`.
- **`gradio` version mismatch:** the Space installs `sdk_version` from
  `README.md`; `requirements.txt` only needs `gradio>=6.20,<7`.
- **Owner is wrong:** delete `studio.db` (or the Space storage) and set
  `STUDIO_OWNER_SUB` before the next login.
