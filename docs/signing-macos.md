# Signing and notarising the Mac app

Without this, macOS refuses to open a downloaded Turnout until the user finds
**Open Anyway** in System Settings, which is exactly where a volunteer gives
up. With it, the Mac app opens with only the ordinary "downloaded from the
internet" question.

This is a one-off job for the person who holds the project's **Apple
Developer account**. It takes about half an hour. You need:

- a Mac,
- the Apple Developer account, signed in with the **Account Holder** role
  (only the Account Holder can create the certificate type used here),
- admin access to the `geocontrol/turnout` repository on GitHub, and the
  GitHub command-line tool `gh` signed in (or use the website in step 6).

Nothing you create here goes into the repository. It goes into GitHub's
encrypted **Actions secrets**, which only the release workflow can read, and
only when it runs for a version tag. Pull requests never see them.

What the release pipeline does with them is in `.github/workflows/build.yml`
(the macOS job): it imports the certificate into a temporary keychain, stores
the notarisation login, runs `briefcase package macOS --identity ...` (which
signs, submits to Apple for notarisation, waits, and staples the ticket to the
`.dmg`), checks the result, and deletes the keychain.

---

## 1. Make a certificate signing request (on your Mac)

1. Open **Keychain Access** (Applications → Utilities).
2. From the menu bar: **Keychain Access → Certificate Assistant → Request a
   Certificate From a Certificate Authority…**
3. Fill in:
   - **User Email Address:** the email of your Apple Developer account.
   - **Common Name:** anything recognisable, e.g. `Turnout Developer ID`.
   - **CA Email Address:** leave empty.
   - Choose **Saved to disk**.
4. Click **Continue** and save the `.certSigningRequest` file to your Desktop.

This also creates the certificate's private key in your login keychain. The
private key never leaves your Mac until you export it in step 3.

## 2. Create the Developer ID Application certificate

1. Go to <https://developer.apple.com/account> and sign in.
2. Open **Certificates, IDs & Profiles → Certificates** and click **+**.
3. Under **Software**, choose **Developer ID Application** (not "Developer ID
   Installer", and not "Apple Development"). Click **Continue**.
4. If asked for a profile type, choose **G2 Sub-CA**.
5. Upload the `.certSigningRequest` from step 1. Click **Continue**.
6. Click **Download**, then double-click the downloaded `.cer` file. It is
   added to your login keychain, next to its private key.

Check it worked. In **Terminal**:

```sh
security find-identity -v -p codesigning
```

You should see a line like:

```
1) 0123…CDEF "Developer ID Application: <Account name> (AB12CD34EF)"
```

The text in quotes is your **signing identity**. The ten characters in
brackets at the end are your **Team ID**. You'll need both. (The Team ID is
also under **Membership details** on the developer site.)

## 3. Export the certificate and its key as a `.p12` file

1. In **Keychain Access**, select the **login** keychain and the **My
   Certificates** tab.
2. Find **Developer ID Application: …**. Click the triangle beside it: there
   should be a private key underneath. If there isn't, the export won't work:
   go back to step 1 on the Mac that made the request.
3. Right-click the certificate → **Export "Developer ID Application: …"**.
4. Save as `turnout-developer-id.p12` (format **Personal Information
   Exchange (.p12)**) on your Desktop.
5. Choose a **strong export password** when asked. Store it in your password
   manager now, next to a copy of the `.p12` file itself. This is the
   project's only copy; Apple can't give you the private key again.

## 4. Make an app-specific password for notarisation

Apple's notary service signs in with your Apple ID, but never with your real
password.

1. Go to <https://account.apple.com> and sign in.
2. Under **Sign-In and Security**, choose **App-Specific Passwords**.
3. Click **+**, name it `Turnout notarisation`, and click **Create**.
4. Copy the password (it looks like `abcd-efgh-ijkl-mnop`) into your
   password manager. Apple shows it only once.

## 5. Turn the certificate into text for GitHub

GitHub secrets are text, so the `.p12` goes in as base64. In **Terminal**:

```sh
base64 -i ~/Desktop/turnout-developer-id.p12 -o ~/Desktop/turnout-developer-id.p12.b64
```

## 6. Add the five secrets to GitHub

| Secret name | Value |
|---|---|
| `MACOS_CERTIFICATE` | the contents of `turnout-developer-id.p12.b64` |
| `MACOS_CERTIFICATE_PASSWORD` | the export password from step 3 |
| `MACOS_SIGNING_IDENTITY` | the signing identity from step 2, **exactly**, without the quotes, e.g. `Developer ID Application: <Account name> (AB12CD34EF)` |
| `MACOS_NOTARY_APPLE_ID` | the email address of your Apple ID |
| `MACOS_NOTARY_PASSWORD` | the app-specific password from step 4 |

**With `gh` (recommended):** each command reads the value from a file or
prompts for it, so nothing lands in your shell history.

```sh
cd path/to/turnout
gh secret set MACOS_CERTIFICATE < ~/Desktop/turnout-developer-id.p12.b64
gh secret set MACOS_CERTIFICATE_PASSWORD      # paste when prompted
gh secret set MACOS_SIGNING_IDENTITY          # paste when prompted
gh secret set MACOS_NOTARY_APPLE_ID           # paste when prompted
gh secret set MACOS_NOTARY_PASSWORD           # paste when prompted
gh secret list                                # five MACOS_ names, no values
```

**Or on the website:** the repository → **Settings → Secrets and variables →
Actions → New repository secret**, once for each row of the table.

Never paste any of these values into an issue, a pull request, a chat or a
commit.

## 7. Tidy up your Mac

```sh
rm ~/Desktop/turnout-developer-id.p12.b64 ~/Desktop/*.certSigningRequest
```

Keep `turnout-developer-id.p12` only in your password manager (or another
encrypted place), not loose on the Desktop.

## 8. Make a signed release and check it

Follow `docs/release-checklist.md` to tag a release. In the **release**
workflow's `build / macos` job you should now see these steps run rather than
skip:

- **Import the Apple signing certificate**: lists one identity.
- **Store the notarisation credentials**
- **Package (signed and notarised)**: notarisation usually takes a few
  minutes; Briefcase waits for Apple's answer.
- **Check the signature and notarisation**: `stapler validate` says the
  validate action worked, and `spctl` says `accepted` with
  `source=Notarized Developer ID`.

Then on a Mac that has never run Turnout, download the `.dmg` from the draft
release, install it, and open it. You should get only the question "Turnout
is an app downloaded from the Internet. Are you sure you want to open it?"
with an **Open** button. Write down the exact wording for
`docs/installing.md`, and remove that guide's "Version 0.1.0 only" note.

### If a step fails

| Where | Message contains | Likely cause |
|---|---|---|
| Import | `MAC verification failed` | `MACOS_CERTIFICATE_PASSWORD` is wrong |
| Import | lists 0 identities | the `.p12` has no private key: redo step 3 on the Mac from step 1 |
| Store credentials | `must end with (TEAMID)` | `MACOS_SIGNING_IDENTITY` was not copied exactly |
| Store credentials | `401` / `Invalid credentials` | Apple ID or app-specific password wrong, or the password was revoked |
| Package | `Unable to find code signing identity` | identity name doesn't match the certificate: copy it again from step 2 |
| Package | notarisation `Invalid` | open the job log: Briefcase prints Apple's notary log, which names the file that failed |

## Looking after it

- **The certificate lasts five years.** Put a reminder in the calendar a month
  before it expires (the date is shown in Keychain Access and on the
  developer site). Renewing is steps 1 to 6 again; apps already signed keep
  working.
- **If the `.p12` or any secret leaks:** revoke the certificate on the
  developer site, revoke the app-specific password at account.apple.com,
  delete the five secrets on GitHub, and start again from step 1.
- **Who can trigger a signed build:** anyone who can push a `v*` tag to this
  repository. Consider a tag protection rule (**Settings → Rules →
  Rulesets**, target tags `v*`) so only maintainers can.
