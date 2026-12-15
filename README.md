# Contour

Contour is a Git review workspace with a side-by-side diff and revision-specific comments.

## Implementation checklist

- [x] Clone a Git server URL into a persistent bare repository and fetch updates.
- [x] Create a review from a base and descendant head. Append new descendant revisions.
- [x] Compare any earlier snapshot with a later one in Files and Commits.
- [x] Browse and search recent commits in New review and Add revision.
- [x] Stack collapsible diffs and find unchanged files by path.
- [x] Post file and line comments on either side of the comparison. Browse every thread in Comments.
- [x] Show Open, Addressed and Resolved with a red flag, green check and stacked blue checks.
- [x] Collapse read comments, grey out read files, and restore archived comments. Each account has its own markers.
- [x] Join or leave a review, vote, and approve the entire review as a joined reviewer.
- [x] Record review events in Activity.
- [x] Start a persistent local instance using Docker Compose.

## Local test

Run this from the checkout.

```sh
docker compose up --build -d
```

Open [Contour](http://localhost:8000), create an account, and choose **Add repository** beside the repository dropdown. Git runs inside the container. For a Git HTTP server on the Windows host, use `host.docker.internal` in the URL. The default listener is loopback-only. Set `REVIEW_PORT` in `.env` if port 8000 is occupied.

The container accepts HTTP(S) and explicit `ssh://` URLs. It uses noninteractive Git authentication. For private repositories, supply a read-only Git credential helper or mount a client key and trusted known_hosts in the container user's home at `/home/review/.ssh`. Keep credentials out of URLs. For servers that redirect a repository URL, enter the final clone URL.

1. Choose the cloned repository and use the commit picker for **Base** and **Revision #1**. Commits that descend from Base are highlighted. Search the picker by commit hash or branch name to find a specific commit.
2. Open **Files** and use the outline to jump to a file. Choose **All files** in the outline to open unchanged files. Expand a hidden range or use **Show full file** in the header. Click a line on either side, or use **File comment** to comment on the whole file.
3. Push new commits to your Git server, then choose **Add revision**. The revision picker lists commits that extend the latest revision. Both pickers show local commits immediately and check the remote in the background. **Refresh remote** forces a fresh check.
4. Sign in as a second user to join, vote and approve the current full review. The previous revision's comments and activity remain available.

Use **Jira settings** on the home page to set the workspace's Jira organization URL. Titles support inline Markdown. Comments and replies also support blocks such as lists and fenced code. Issue keys outside code and existing links point to the configured Jira organization.

One Compose volume holds the DB, session key, and clones. This is a shared review space. Anyone with an account can view its cloned code. Set `REVIEW_INVITE_CODE` in `.env` before inviting users. If deploying behind an HTTPS reverse proxy, also set `REVIEW_SECURE_COOKIE=1`.

Run the disposable HTTP-clone and review workflow test with:

```sh
docker compose run --rm review python -m unittest -v test_workflow
```
