# Contour

Contour is a Git review workspace with a side-by-side diff and revision-specific comments.

## Implementation checklist

- [x] Clone a Git server URL into a persistent bare repository and fetch updates.
- [x] Queue large clones, track progress, choose a size filter and see disk usage.
- [x] Load Git LFS assets on demand and verify their size and SHA-256.
- [x] Select one or more commits per revision, compute the base and isolate selected changes.
- [x] Compare any earlier snapshot with a later one in Files and Commits.
- [x] Search recent commits and combine Git author and branch filters in both pickers.
- [x] Stack collapsible diffs and find unchanged files by path.
- [x] Post file and line comments on either side of the comparison. Browse every thread in Comments.
- [x] Reply at any depth and edit your own messages in place. Hover over **(edited)** for the last edit time.
- [x] Preview UE 5.8 external actors, Blueprints, materials and data assets and discuss individual fields on either revision.
- [x] Show Open, Addressed and Resolved with a red flag, green check and stacked blue checks.
- [x] Collapse read comments, grey out read files, and restore archived comments. Each account has its own markers.
- [x] Join or leave, vote, approve, deny, archive and reopen reviews.
- [x] Record review events in Activity.
- [x] Start a persistent local instance using Docker Compose.

## Local test

Run this from the checkout.

```sh
docker compose up --build -d
```

Open [Contour](http://localhost:8000), create an account, and choose **Add repository** beside the repository dropdown. Git runs inside the container. For a Git HTTP server on the Windows host, use `host.docker.internal` in the URL. The default listener is loopback-only. Set `REVIEW_PORT` in `.env` if port 8000 is occupied.

The container accepts HTTP(S) and explicit `ssh://` URLs. It uses noninteractive Git authentication. For private repositories, supply a read-only Git credential helper or mount a client key and trusted known_hosts in the container user's home at `/home/review/.ssh`. Keep credentials out of URLs. For servers that redirect a repository URL, enter the final clone URL.

1. Choose the cloned repository and open **Revision #1**. Select one or more commits. Combine search with **Author** and **Branch** to narrow results. The count opens your selection, including commits hidden by filters. Click **Use commits**, then **Create review**. A blank title uses the last selected commit in Git history.
2. Open **Files** and use the outline to jump to a file. Choose **All files** in the outline to open unchanged files. Expand a hidden range or use **Show full file** in the header. Click a line on either side, or use **File comment** to comment on the whole file.
3. Push new commits to your Git server, then choose **Add revision**. The revision picker lists commits that extend the latest revision. Both pickers show local commits immediately and check the remote in the background. **Refresh remote** forces a fresh check.
4. Join to vote or approve the entire review. Approval sets your vote to thumbs up. Owners and joined reviewers can deny, archive or reopen a review under **Change state**. Reopening clears approval and retains votes. The home page shows all requesters and states until you filter it.

### How selected commits work

Choose commits on a single line of descent. Contour orders them by ancestry, regardless of click order. Base is the first parent of the earliest commit, or an empty tree for a root commit. Each new revision builds on the prior reviewed snapshot. A merge commit contributes its changes relative to its first parent.

Contour applies just the selected changes in its local bare clone. It keeps original commit IDs for the Commits tab and pins comparison snapshots under `refs/contour/snapshots/`. It never pushes to the source repository. Reviews created before multi-select retain their original comparisons and commit ranges.

If skipped edits overlap a selected change, Contour uses the selected commit's actual version of the affected file. Comparisons spanning that conflict show both file states with a warning and no change highlighting. That file can include edits from skipped commits. Other files retain normal highlighting. Include the missing dependencies in your selection to avoid this ambiguity.

Use **Jira settings** on the home page to set the workspace's Jira organization URL. Titles support inline Markdown. Comments and replies also support blocks such as lists and fenced code. Issue keys outside code and existing links point to the configured Jira organization.

One Compose volume holds the DB, session key, and clones. This is a shared review space. Anyone with an account can view its cloned code. Set `REVIEW_INVITE_CODE` in `.env` before inviting users. If deploying behind an HTTPS reverse proxy, also set `REVIEW_SECURE_COOKIE=1`.

## Large repositories

Choose **Add repository**. All three modes keep commit history and support later fetches.

| Mode | Initial Git contents |
| --- | --- |
| Partial (default) | Commits, trees and files below the chosen threshold, initially 1 MiB. Choose 1–1024 MiB. |
| Blobless | Commits and trees. Git fetches file contents as needed. |
| Full clone | All reachable Git objects. Suitable for servers without filtering. |

Partial and blobless clones require server-side Git filtering and access to deferred objects. Contour checks for filter support before cloning. If unsupported, use **Try again** and explicitly select **Full clone**, or enable filtering on the Git server. A full clone can take substantial disk space. Adding an existing URL selects its current clone and preserves its mode and reviews.

You can leave the page while an import runs. The home page shows the current Git stage and a percentage when Git supplies one. The user who started the import can cancel it. A single background worker processes the SQLite queue in order across Gunicorn workers. There is no initial clone deadline. After a container restart an interrupted clone starts again from the beginning. Keep the existing data volume when upgrading. No extra service is needed.

The selected repository shows its allocated disk usage including the LFS cache. Opening files can grow both Git and LFS storage. Keep the remote accessible for missing objects. The cache has no automatic eviction.

The image includes Git LFS. Opening a supported LFS-backed Unreal asset fetches just the versions being compared. For non-previewable LFS files, use the revision-specific download links. LFS authentication must work from inside the container and may require separate HTTPS access even for SSH remotes. Contour checks each object's size and SHA-256 before use. The per-object LFS download timeout is 90 seconds.

## Unreal Engine 5.8 preview

Open a changed `.uasset` in **Files**. The Linux container reads the two Git blobs on demand using Python. No Unreal installation, export step or project code is required. Only the currently opened file is decoded.

- **External actors** show the actor label, level, class, GUID, component overrides, asset references and saved relative transforms. Hover over compact coordinates for the full values. Missing overrides can mean inherited defaults.
- **Blueprints** separate Components, Variables, Functions, Macros, Event Graph and Defaults. Graphs open in **Split** with synchronized views. Select either revision to view it alone. Drag to pan, scroll to zoom, use **Fit** for an overview or **Next change** to focus a changed node. **Expand** opens a larger view. Press Escape to return.
- **Materials and material functions** open in the same split graph viewer. Inspect expression properties, inputs, channel masks, connections and material outputs. Dashed wires trace named reroutes with a unique saved variable ID. Click a value to discuss it on that revision. **Settings** shows saved material options. Connections use the saved output index. Only connected output pins are reconstructed.
- **Material instances** show the parent, saved overrides and static parameters. Parameters match by name, association and layer index, so reordering them preserves discussions. **Material parameter collections** match by unique saved ID across renames and fall back to the parameter name for missing or duplicate IDs.
- **Data assets** separate properties and owned subobjects. Inspect nested structs and asset references, or expand unchanged fields for context. Fields with discussions stay visible. Arrays compare by index, maps by key and sets by member. Contour recognizes data asset classes by name or by the asset registry’s `NativeClass` tag, including custom classes that save this tag.
- Click a node or pin to open its discussions and add a comment on that revision. Blue bubbles count threads. A solid bubble means the node, a property or a pin has a comment. An outlined bubble means all its threads are on connected pins. The panel labels connected threads with their original target. **View in diff** in the Comments tab opens the matching graph.
- The reader uses saved editor positions and adjusts spacing for readability. Layout and compiler messages do not count as changes. Component templates and saved overrides are local to the Blueprint. The preview cannot infer inherited components that are absent from the package.
- Expand unchanged fields to inspect more context. Click either side of a row to start a thread. Comments follow the selected revision, path and field when you change the comparison.

This is a partial view of versioned UE 5.8 editor packages (UE5 package version 1018). It does not evaluate graphs, render shaders, load inherited values, reconstruct world transforms or decode every native struct, container or custom serialization format. Expression matching uses saved GUIDs and falls back to object names for missing or duplicate GUIDs. A field absent on one side may have been skipped. A preview with zero changes only means the decoded fields match. Use the editor to verify changes outside that scope.

Unsupported assets, unavailable LFS objects, malformed packages and blobs above 16 MiB retain file comments. The reader also bounds table sizes, field count and preview text. The test suite creates synthetic packages and needs no game content.

Run the reader tests and disposable HTTP-clone and review workflow from the current image.

```sh
docker compose run --rm review python -m unittest -v
```
