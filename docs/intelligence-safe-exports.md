# V8.04e — Atomic local evidence export

Existing CLI Demand Brief, RSS headline, Watch evidence, research reports,
source composition and article JSON file writers now use one internal UTF-8 publication helper. The old
exclusive-create writers prevented overwrites but exposed a final pathname
during writing; an abrupt stop could leave a truncated artifact.

The helper validates encoding and enforces a conservative 16 MiB encoded
payload cap. It stages a file in the existing operator-selected directory
using the standard library's exclusive temporary-file creation (restrictive
mode on POSIX), checks write length, flushes and fsyncs before publication.
Exclusive exports use same-filesystem hard-link creation, which fails
if another writer or a dangling link occupies the destination. No direct
write or unsafe overwrite fallback is used if hard links are unsupported.
Explicit legacy article replacement uses atomic replacement, refuses
existing symlinks, nonregular and multiply-linked files, and preserves
the earlier bytes if staging fails. Existing formats and CLI options
remain unchanged. Article export logs use fixed messages instead of
local filenames or raw filesystem errors.

Normal failures remove the staging file and leave the destination
absent or unchanged. A failure to unlink staging is surfaced separately,
including whether the complete final file was already published. A
process killed before publication may leave a hidden staging file;
a kill after publication but before unlink may leave a second name for
the same complete bytes. Manual inspection and removal of a known
staging file is an operator action, not an automatic deletion policy.

This is single-file publication, not a multi-file transaction, a
backup or a disaster-recovery mechanism. The directory must be trusted
and controlled by the operator; concurrent directory/path substitution
is not covered. Same-filesystem link/rename semantics and appropriate
filesystem support are required; network filesystems and Windows
deployment were not separately verified here. File fsync is not directory
fsync or a power-loss durability guarantee. No source-specific licensing,
redaction of evidence content, secure media erasure, or rights clearance
is established by safe publication. No provider calls, live data changes,
new dependencies, scheduled work or public-tool changes.
