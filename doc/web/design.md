# web: the coo UI

Design brief for Claude Code. `web` is the one UI for all coo services. It is a static website that calls the services' APIs, and has no backend of its own. Read [the monorepo design](../architecture.md) first.

**Keep it thin:** if something isn't described here, don't add it. Phase 1 has the `papers` screens only: no menu, home page or placeholders for other services.

## 1. Architecture

```
Browser ── CloudFront ──┬── /*             → S3 web bucket (static UI)
   │                    └── /api/papers/*  → papers API Gateway
   ├── sign-in ── Cognito (coo-common)
   └── direct upload and download, short-lived links ── papers files bucket
```

| Part | Choice |
| --- | --- |
| UI | React, Vite, TypeScript, plain CSS. No other runtime libraries |
| Hosting | A private S3 bucket behind CloudFront |
| Infrastructure | AWS SAM, one stack (`coo-web`), `us-east-1` |

- **One address for everything.** CloudFront sends each service's `/api/<service>/*` to that service's API, so the API calls need no CORS. A new service later is one more CloudFront route.
- CloudFront passes the `Authorization` header and query string through to the API, and never caches API responses.
- The stack reads the API and files bucket domains from `/coo/papers/api-domain` and `/coo/papers/files-domain`.
- The UI uses only the documented APIs. It never reads a service's tables or buckets, except through the short-lived links an API returns.

## 2. Sign-in and security

| Area | Rule |
| --- | --- |
| Sign-in | coo's own form: email and password with a "Trust this device" checkbox, then the authenticator code. They go straight to Cognito and are never stored or sent to a coo service. A forgotten password and a new user's first sign-in use Cognito's hosted pages, with PKCE and `state` |
| Staying signed in | The access token lasts 1 hour. It is kept in `sessionStorage`, so a reload in the same tab doesn't ask again |
| Trusted device | Keeps the user signed in for 30 days without a password or code, by storing Cognito's refresh token in `localStorage`. Signing out revokes and removes it. It never happens unless the user ticks the box |
| Browser | Security headers from CloudFront: HSTS, `nosniff`, `no-referrer`, and a content policy that allows only the app itself, the Cognito domain and the papers files bucket |

**Why our own form.** Cognito's hosted page can't have an extra checkbox. The cost: the page now handles the password, so a harmful script in it could read one. Keep the content policy strict and load no outside scripts.

**A lost or stolen trusted device.** Anyone who can unlock it can open the documents. Run `aws cognito-idp admin-user-global-sign-out` for the user: it ends every device's trust, and access stops within an hour.

## 3. Papers screens

One page with two views, using only [the papers API](../papers/design.md). The open document is in the URL as `?document=<id>`, so there is no router and no rewrite rule in CloudFront.

While a visible document is `uploading` or `processing`, or one of its files hasn't arrived, poll every 3 seconds. Fill the filter menus from the `filters` part of the list response. If a document has more pages than `pagesRead`, say so.

**List**

```
coo                                                [Upload] [Subjects]  Sign out
[ Search documents…  ] [Subject ▾] [Type ▾] [Tag ▾] [Status ▾] [Field ▾]
────────────────────────────────────────────────────────────────────
Alex passport                                        passport
US passport, Alex Doe, expires Dec 2030              Dec 23, 2026
────────────────────────────────────────────────────────────────────
Car insurance                                        Reading…
```

- **Upload** opens a small dialog: the document's name, filled in from the first file's name, and a drop zone for one or more files. Each file can have a label, such as "front" or "back". The dialog says that several files make one document. It shows progress and closes when done; if any file fails, nothing is kept.
- "Extract fields with AI" is a checkbox in the dialog, off by default, also when adding files. Without it, nothing is sent to the model. A document with files that weren't read says so, and offers the same action once unlocked.
- Each row is one document. It shows the name, the number of files if there are several, the second name, subject, tags and expiry date in muted text, type, date and reading status ("Reading…", or "No details" with "Try again").
- Every document is listed and opens with its preview, even if AI hasn't read it or couldn't. Its page then shows the reason and the document, without a values panel.
- The list shows current documents. The Status filter shows archived ones, or both.
- Each row has a checkbox, and "Select all" above the list selects every document shown. With any selected, a box there adds tags to all of them, separated by commas. The documents keep the tags they have. Documents that a filter hides are never tagged.
- Filters are kept in the URL.

**Document**

```
← Documents  Alex passport                            🔒
            US passport, Alex Doe, expires Dec 2030
┌───────────────────────┐   [ Find a value…             ]
│                       │   Passport number   •••• 4492   [Show] ★ ⧉
│    document preview   │   Date of expiry    Dec 1, 2030            ☆ ⧉
│                       │   Nationality       United States          ☆ ⧉
└───────────────────────┘   Read by AI. Check against the document.
```

- **Unlock.** The page opens locked, with a closed padlock at the top: nothing on it can be changed. Pressing it unlocks the page: the padlock opens and turns blue, every value becomes a box, and the page shows Add files, Delete, Remove and Archive. A changed box gets Save and Undo; Enter saves and Esc undoes. Lock, or leaving with "← Documents", asks before dropping changes that aren't saved.
- **Properties** sit under the title: subject, type, issue date, expiry date, tags, status and description. An empty one shows "Not set". Tags are typed separated by commas. The subject box suggests known subjects and accepts a new one. One button archives a document or makes it current.
- **Find a value** filters the list as you type, by label and by value. Clearing it brings back the full list to scroll.
- **Copy** is an icon beside every value, properties included. It copies the full stored value, including hidden ones without showing them, and briefly turns into a tick. Screen readers hear "Copied".
- **Mark** is a star beside every value. A filled star means the value is on the document's card. Marking needs Unlock; a locked page shows only the filled stars.
- **Add field** appears at the end of the values once unlocked, also on documents AI hasn't read. It asks for a name, a kind (text, date or number) and a value, and whether to hide it. The field is marked "Added", and works like the others.
- Clearing a value removes the field. A corrected value is marked "Edited".
- Values with `check` set show "Check this" beside them. Correcting the value clears it, and so does "It's right".
- Sensitive values show only their last four characters until "Show" is pressed. Values shorter than eight characters show dots only. A hidden value must be shown before it can be changed.
- The preview uses the browser's own image and PDF display. "Open" shows it in a new tab.
- **Full screen.** Clicking a preview opens the file over the whole screen. A picture starts fitted; the buttons, + and −, a pinch, Ctrl and the wheel, or a double-click zoom up to 800%, and dragging moves it. A PDF uses the browser's own viewer, which has pages, scrolling and zoom, so no PDF library is needed. On touch screens a PDF opens in a new tab instead, because phones show only its first page inside a page.
- With several files, their previews are stacked in order, each under its label. Each file has its own Download, Open and Remove, and its label can be edited.
- On phones, the values come first and the previews sit below.
- Delete asks for confirmation.

**Subjects** (`?page=subjects`). A list of every subject with its number of documents. The name opens the subject's page. Rename changes it on all of them, and asks first if the new name is another subject, because that merges the two. Remove asks first, and keeps the documents. A new subject is made by typing it on a document.

**Subject** (`?page=subject&subject=<name>`). The cards of all the subject's documents, archived ones last. A card shows the document's name, which opens it, and its marked values, each with a copy icon. Hidden values need Show here too. The subject on a locked document links to this page.

**Style.** Modeled on wiz.io: bright blue `#0254ec` on white, pale blue buttons, pink tags and thin pink lines, pill-shaped buttons and boxes, and rounded cards and dialogs with an outline that goes from blue to pink. Titles have no background. The dark theme follows Wiz's console instead: near-black, gray buttons and lines, a softer blue and purple tags. The colors are at the top of `styles.css`, each with a light and a dark value; text keeps a contrast of at least 4.5. Titles use Poppins and the rest DM Sans. Both are free (OFL) and served from the site itself, because the content policy allows no other address. Buttons at least 44 px on touch screens, full keyboard use, and every status shown as a word.

**Local demo.** `npm run demo` in `web/` shows the UI at `http://localhost:5173` with made-up documents, before anything is pushed. It runs the real papers code over an in-memory stand-in for AWS and a fake AI, so nothing leaves the computer. It needs `papers/.venv` with the packages of `papers/tests/requirements.txt`. Nothing in `web/demo/` is part of the build.

## 4. CI/CD

Write one GitHub Actions workflow, `.github/workflows/deploy-web.yml`, modeled on `deploy-frontend.yml` in [`ronend/organizer`](https://github.com/ronend/organizer/tree/main/.github/workflows). Follow the shared rules in the monorepo design.

It runs on a push to `main` that changes `web/**`, or by hand, and uses the GitHub Environment `web-prod`.

1. Check out the code and set up Node.
2. In `web/`, run `npm ci && npm run build` with the `VITE_*` variables below. The build includes the type check.
3. Sign in to AWS with the deploy role.
4. In `web/iac/`, run `sam deploy --no-confirm-changeset --no-fail-on-empty-changeset`. There are no Lambdas, so there is nothing to `sam build`.
5. `aws s3 sync web/dist/ s3://${{ vars.FRONTEND_BUCKET }} --delete`
6. Invalidate `/*` in CloudFront.

Unlike organizer's, this workflow also deploys the UI's own infrastructure (step 4). The deploy role covers CloudFront and the web bucket, and can read `/coo/*` in Parameter Store.

| Variable in `web-prod` | Value |
| --- | --- |
| `VITE_COGNITO_DOMAIN` | Sign-in domain, from the `coo-common` outputs |
| `VITE_COGNITO_CLIENT_ID` | App client ID, from the `coo-common` outputs |
| `FRONTEND_BUCKET` | Web bucket name, from the `coo-web` outputs |
| `CF_DISTRIBUTION_ID` | CloudFront distribution ID, from the `coo-web` outputs |

The sign-in return address is the page's own address (`window.location.origin`), so it needs no variable.

## 5. Build order

```
web/
├── src/          App.tsx  SignIn.tsx  auth.ts  http.ts  url.ts  styles.css
├── src/papers/   DocumentList.tsx  BulkTags.tsx  DocumentView.tsx  Upload.tsx  Editable.tsx  Properties.tsx  Subjects.tsx  SubjectPage.tsx  AddField.tsx  Icons.tsx  Viewer.tsx  api.ts  format.ts  lock.ts
└── iac/          template.yaml  samconfig.toml
```

**Step 1: sign-in and hosting.** The stack, the workflow, sign-in, and a page that lists file names from the papers API.
- [ ] A push to `main` that changes `web/` deploys the UI and nothing else
- [ ] Signing in and out works, and the page lists the user's own files
- [ ] The refresh token is stored only on a trusted device, and the password never

**Step 2: papers screens.**
- [ ] Upload, find a value and copy it, using only the keyboard and on a phone
- [ ] Correct a value, reload, and find the file by the corrected value
- [ ] Copying a hidden value doesn't reveal it
- [ ] Upload a front and back as one document, and add and remove a file later
