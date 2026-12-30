# Hosted accounts

## Sign in with GitHub

If your administrator [enabled GitHub](hosting.md#enable-github-sign-in),
choose **Continue with GitHub** to request access. New applicants need a
verified primary GitHub email. An administrator reviews the request in
**Administration → Members → Access requests**. Compare the numeric GitHub ID
and email with the person you expect before approving. Approval creates a
member, never an administrator. Sign in with GitHub again after approval.
Waiting and rejected applicants have no Trace session. A rejection persists
across sign-in attempts.

**Already have a Trace account?** Sign in with your password first. In
**Account → Sign-in methods**, select **Link GitHub account**, confirm your
password and authorize GitHub. You keep your Trace email, role, projects and
agent credentials. Matching email addresses never link accounts automatically.
You can now use either method. To disconnect GitHub, confirm your password
with **Unlink GitHub account**.

To switch to GitHub only, choose **Switch to GitHub only**, verify the linked
GitHub account, then confirm your current password within ten minutes. At least
one active administrator must keep a password. A GitHub-only member can verify
GitHub and **Set password** to switch back. If you lose access to GitHub
without a password, ask an administrator for a reset link. Email self-service
recovery is unavailable for GitHub-only accounts. Redeeming a password reset
link disconnects GitHub; link it again only after securing the account.

## Invite someone

After [setting up the first administrator](hosting.md), open **Administration**,
open **Members**, enter an email and select **Create invitation**. Copy the link and send it
privately. Trace does not email it. The recipient has seven days to open it,
choose a display name and password (12–256 characters), then sign in.
Administrators can revoke pending invitations, disable accounts and issue
one-use password reset links.
Use the invitation filter to see pending or all invitations. You can invite
again after revoking an invitation or after it expires.

## Recover a forgotten password

Select **Forgot password?** on the sign-in screen, enter your account email
and select **Send reset link**. The confirmation does not say whether an
address is registered.

Open the email link and **submit your new password before the countdown
ends**. Each link works once and expires 30 minutes after Trace creates it.
Opening the link doesn't restart the timer. The email shows the deadline in
UTC, and the reset page shows it in your local time.

If the link expires, select **Request a new link**. After a successful reset,
sign in with your new password.

If email recovery is unavailable or the message doesn't arrive, check your
spam folder and ask an administrator for a reset link.

## Share a project

Projects start private. Owners, editors and viewers can open **Share** in the
tab bar next to **Inspect**, or choose **Share project…** from the app menu.
Only the owner can change access, transfer ownership or archive the project.

Under **General access**, the owner can choose **Private**, **Can view** or
**Can edit** for all active Trace members. **Copy link** copies a link ending
in `#/projects/<slug>`; recipients still need access to open it. Disabling the
owner pauses workspace-wide general access.

**Can edit** lets every active member, including administrators and their MCP
clients, save revisions and run jobs against the owner's firmware storage
budget. Select **Allow editing** to confirm before enabling it.

To add a person, the owner can search active Trace accounts by name or email
after typing at least two characters, or enter an exact email. Choose a role
and select **Save access**. Searching requires the owner's browser session.
When SMTP is configured, the optional **Email them about this** checkbox sends
an asynchronous notification for new grants and role changes submitted with
the form. Changing a role directly in the member list does not send an email.

- **Viewer:** inspect the design, revisions, job results, firmware runs, pins,
  simulation results, artifacts and project notes. Viewers cannot read serial
  output or switch a device on.
- **Editor:** also save revisions, restore history and run jobs or simulations.
  Editors add notes and can edit or remove any note.
- **Owner:** also change access, remove members and archive the project. Owners
  have the same note permissions as editors.

Editors and their MCP clients can record and withdraw [release decisions](manufacturing.md)
with a reason. Production builds do not require a separate owner sign-off.

Agents, meaning connected MCP clients, act with their editor's or owner's
project permissions, but they can change only the notes that agents wrote. They
cannot edit or remove notes that people wrote. Everyone with access sees each
note's writer: the account's display name and, for agents, the client name when
it is known. Removing a note is permanent. On servers with accounts,
the removal appears in Administration's activity. Without accounts Trace cannot
check who is asking: it counts every MCP request as an agent's and every other
request as a person's.

Direct members can see the owner and active collaborators in Share. They can
leave the project: if it is private, Trace returns them to Project Home; if
general access is enabled, they stay with workspace access. Workspace-only
viewers and editors see the owner's display name and General access, but not
member emails.

The owner can **Transfer ownership** to an existing active project member
using a browser session. The previous owner becomes an Editor. When SMTP is
configured, Trace automatically notifies the new owner.

Project Home offers **All**, **Mine**, **Shared with me** and **All members**
filters. Cards show owner and access labels. The project switcher groups broadly
accessible projects under **Open to all members**.

An administrator manages accounts and can review usage and activity. Activity
shows project names, but the administrator role alone grants no access to designs.
Filter Activity by category or select **Failures only**. Project names are unique across the
site, including projects you cannot see. Removing access stops further reads
and writes; it cannot recall downloaded copies.

## Archive and restore a project

In **Share project**, select **Archive project** and confirm. The project is hidden
from everyone, but its files and history are kept. Select **Restore** on the
archived screen, or restore it later from **Account** under **Archived projects**.
Restoring from the archived screen opens the project. Restoring from Account
leaves you on the current page. Members regain their previous access.

## Your system notes

Every account has its own [system notes](system-notes.md), set up under
**System notes…**. Other members, project owners and administrators can't open them
in Trace. Agents use the notes of the account that connected them, also in
projects that others share with you.

## Manage sign-ins and AI clients

Open **Account** to review sessions, change your password or disconnect an MCP
client. Browser sessions expire after seven idle days or 30 days total. Changing
or resetting your password signs you out of browsers and disconnects MCP clients.
An administrator disabling your account also disconnects them.

For [Streamable HTTP MCP](byoh.md), connect to `/mcp`, sign in and review the
client before allowing access. Trace supports authorization code with S256
PKCE, dynamic client registration and rotating refresh tokens. Clients act
with your current project permissions, can read and change your system notes, and
have to sign in again after about 30 days without use.

## Usage limits

Each account may have two queued or running worker jobs. The shared queue limit
still applies. An account may also have four queued or running
[firmware runs](firmware-lab.md#hosted-limits). Simulations are not limited per account: they wait for their turn,
and the queue goes by people, so that nobody has to wait for somebody else's many
runs. Your page and your agents count separately. Every member with access to a
project sees its runs, and owners and editors may stop them and change the
[time limit](simulation.md#long-simulations) of the project. A run goes on when its
member signs out or leaves the project. Administrators can review activity, job counts, durations and failures. Usage is not billed.
