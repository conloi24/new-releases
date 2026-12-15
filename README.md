# New releases tracker

Once a month, GitHub runs `releases.py`, pulls last month's English-language
movies and new TV series from TMDB, and updates a web page you can bookmark.
No AI and no tokens are used when it runs.

## One-time setup (about 10 minutes)

1. **Create the repository.** On github.com click **+** > **New repository**.
   Name it `new-releases`, choose **Public**, and click **Create repository**.

2. **Upload the files.** In the new repo click **uploading an existing file**.
   Drag in everything from this folder (`releases.py`, `my_list.json`,
   `README.md`, and the `data` and `docs` folders), then click **Commit changes**.
   If the empty `data` folder doesn't upload, that's fine.

3. **Add the workflow file.** Click **Add file** > **Create new file**.
   In the name box type exactly `.github/workflows/monthly.yml`
   (typing the slashes creates the folders). Paste in the contents of the
   separate `monthly.yml` file, then click **Commit changes**.

4. **Add your TMDB key as a secret.** Go to **Settings** > **Secrets and
   variables** > **Actions** > **New repository secret**. Name: `TMDB_API_KEY`.
   Value: your TMDB key. Click **Add secret**.

5. **Allow the workflow to save results.** Go to **Settings** > **Actions** >
   **General**, scroll to **Workflow permissions**, choose **Read and write
   permissions**, and click **Save**.

6. **Turn on the web page.** Go to **Settings** > **Pages**. Under **Build and
   deployment**, set Source to **Deploy from a branch**, Branch to **main**
   and folder to **/docs**, then click **Save**.

7. **Run a test.** Go to the **Actions** tab > **Monthly releases** >
   **Run workflow**. Type `2026-11` in the month box and run it.
   It takes about a minute. Open the finished run and expand **Build report**
   to see the log.

8. **Open your page** at `https://YOUR-USERNAME.github.io/new-releases/`
   (the first publish can take a few minutes). Bookmark it, and add it to your
   phone's home screen if you like.

After that it runs by itself on the 1st of each month and adds the previous
month. You can also run any month by hand from the Actions tab.

## Notes

- If a run fails, GitHub emails you. The log shows what went wrong.
- GitHub pauses scheduled workflows in repos with no activity for 60 days.
  The monthly report counts as activity, so this shouldn't happen. If it
  ever does, GitHub emails you and one click re-enables it.
- `my_list.json` holds the TMDB IDs from your spreadsheet. It only adds an
  "on your list" tag so you can spot titles you already track. It is not
  required, and nothing is hidden. To refresh it, replace the file with a new export.
- Settings such as genres, networks, streaming services and how many "Top
  picks" to show are at the top of `releases.py`.
