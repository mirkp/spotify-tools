# Running the tracker on a server

`tracker.py watch` has to run all the time to see every play and skip, so it lives on a small
always-on server: Google Cloud's free e2-micro works. Then listening on any device counts, even
when your laptop is closed. Setup takes about 30 minutes.

What runs there, in `~/spotify-tools/`:
- `playlist-tracker`: a service running `tracker.py watch`. It starts on boot and restarts itself
  if it crashes.
- `dashboard-sync` (optional): a timer that uploads the dashboard's data to Google Drive every
  10 minutes (see the main README).

## 1. Create the server

1. At https://console.cloud.google.com, create a project. Set up billing (the free tier still
   needs a card), and add a **$1 budget alert** under **Billing → Budgets & alerts** so you hear
   about any charge.
2. Go to **Compute Engine → VM instances → Create instance** and change only these settings:

   | Setting | Choose |
   |---|---|
   | Region | **us-central1**, **us-west1** or **us-east1** (the free ones) |
   | Machine type | **E2** series → **e2-micro** |
   | OS and storage → Change | Debian. **Boot disk type: Standard persistent disk**, 10 GB |
   | Data protection / backups | **No backups** (snapshots cost money) |
   | Security → Access scopes | **Set access for each API**, then **Google Drive: Enabled** (only for the dashboard) |

   The page's cost estimate doesn't subtract the free tier; ignore it. The disk type matters most:
   the default (Balanced) is *not* free.

## 2. Connect from your Mac

1. Install the Google Cloud CLI, then log in and pick the project and the server's zone:
   ```bash
   brew install --cask gcloud-cli
   ```
   ```bash
   gcloud init
   ```
2. Tell the scripts which server to use:
   ```bash
   cp server/server.env.example server/server.env
   ```
   Then edit `server/server.env`: `PLAYLIST_SERVER` is `<your user>@<instance name>` and
   `PLAYLIST_ZONE` is the zone, both from the VM instances page. This file stays on your Mac
   (it's in `.gitignore`).
3. Check that it works (the first time, it creates an SSH key; press Enter at the prompts):
   ```bash
   bash server/run.sh "mkdir -p server data && python3 --version"
   ```

## 3. Copy everything over and start it

First run `python3 tracker.py setup` on your Mac once, so `config.json` (your playlist) and
`.spotify_token.json` (your Spotify login) exist. Then, with your values from `server.env`:

```bash
. server/server.env
```
```bash
gcloud compute scp --zone="$PLAYLIST_ZONE" ./*.py config.json .spotify_token.json "$PLAYLIST_SERVER:spotify-tools/"
```
```bash
gcloud compute scp --zone="$PLAYLIST_ZONE" server/*.sh "$PLAYLIST_SERVER:spotify-tools/server/"
```

Add `genres.json` to the first copy if you made one. If you're moving an existing tracker, also
copy its data: `gcloud compute scp --zone="$PLAYLIST_ZONE" --recurse "server-data/*" "$PLAYLIST_SERVER:spotify-tools/data/"`.

Start it, with your timezone so report times match your clock:
```bash
bash server/run.sh "bash server/install.sh America/Chicago"
```

You should see **active (running)**. Don't run `watch` on your Mac as well: every song would count
twice.

**Phone alerts (optional):** add `"ntfy_topic": "some-long-random-name"` to the server's
`config.json` and subscribe to that topic in the free ntfy app. Anyone who knows the topic name
can read the alerts, so make it hard to guess.

**Dashboard (optional):** see "Insights and the dashboard" in the main README. It needs the
Google Drive access scope from step 1, a Drive folder shared with the server's service account
(Google Cloud → IAM; it ends in `-compute@developer.gserviceaccount.com`), and
`data/drive_files.json` on the server. Then run `bash server/run.sh "bash server/drive_setup.sh"`.

## Using it

```bash
bash server/remote.sh review     # or scores, top 20, sort, sort --fast, report, elsewhere
bash server/pull.sh              # copy the server's data into server-data/ (read-only)
bash server/deploy.sh            # after changing code: run the tests, copy it over, restart
bash server/run.sh "sudo journalctl -u playlist-tracker -n 50 --no-pager"   # the tracker's log
```

The two files in `server/desktop/` run `sort` and `scores` with a double-click.

## If something goes wrong

- **The log says "Spotify is limiting requests… Pausing until HH:MM":** Spotify blocked the app for
  asking too often. It resumes by itself and fills in plays from history (skips in that time are
  lost). If it happens often, slow down the check schedule at the top of `tracker.py`.
- **"Spotify login needed":** on your Mac, run `python3 tracker.py scores` and log in in the
  browser. Then copy the new `.spotify_token.json` over (as in step 3) and run
  `bash server/run.sh "sudo systemctl restart playlist-tracker"`.
- **The dashboard looks stale:** `bash server/run.sh "systemctl status dashboard-sync.service --no-pager"`.
  A 404 from Drive means the folder is no longer shared with the server's service account.
- **An SSH command hangs:** Google's SSH is occasionally slow to connect. Stop it and try again.

## Costs

The e2-micro server, a standard disk up to 30 GB and this tracker's small network use are within
Google's always-free limits in the three regions above. Avoid balanced or SSD disks, snapshots
and backups: they aren't free. Your budget alert emails you if anything starts costing money.
