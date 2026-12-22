# Hosted accounts

## Invite someone

After [setting up the first administrator](hosting.md), open **Administration**,
enter an email and select **Create invitation**. Copy the link and send it
privately. Trace does not email it. The recipient has seven days to open it,
choose a display name and password (12–256 characters), then sign in.
Administrators can revoke pending invitations, disable accounts and issue
one-use password reset links.

## Recover a forgotten password

If **Forgot password?** appears on the sign-in screen, enter your account email
and select **Send reset link**. Open the link within 30 minutes, choose a new
password and sign in again. Each link works once. The confirmation does not
say whether an address is registered.

If email recovery is unavailable or the message doesn't arrive, check your
spam folder and ask an administrator for a reset link.

## Share a project

Projects start private. Select a project, open **Share project**, enter the
member's account email, choose a role and select **Save access**.

- **Viewer:** inspect the design, revisions, job results and artifacts.
- **Editor:** also save revisions, restore history and run jobs or simulations.
- **Owner:** also change access, remove members and archive the project.

An administrator manages accounts and can review usage and activity. That
role alone grants no access to designs. Project names are unique across the
site, including projects you cannot see. Removing access stops further reads
and writes; it cannot recall downloaded copies.

## Manage sign-ins and AI clients

Open **Account** to review sessions, change your password, disconnect an MCP
client or revoke a personal token. Browser sessions expire after seven idle
days or 30 days total. Changing or resetting your password revokes sessions,
personal tokens and MCP grants.

For [Streamable HTTP MCP](byoh.md), connect to `/mcp`, sign in and review the
client before allowing access. Trace supports authorization code with S256
PKCE, dynamic client registration and rotating refresh tokens. Clients act
with your current project permissions. If a client needs a bearer token,
create a named personal token and copy it immediately into the client's
secret store. Personal tokens expire after 365 days.

## Usage limits

Each account may have two queued or running worker jobs and one synchronous
simulation at a time. The shared queue limit still applies. Administrators
can review activity, job counts, durations and failures. Usage is not billed.
