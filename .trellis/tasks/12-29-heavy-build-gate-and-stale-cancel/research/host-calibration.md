# Calibration of step 1

Measured with sample processes on macOS 27.4 (arm64) and on Linux 6.12 in a container (Python 3.12, Debian).

| Question | macOS | Linux |
| --- | --- | --- |
| PID, PGID, session and start identity after `exec` | unchanged | unchanged |
| Own process readable without privileges | yes (`proc_pidinfo`, `PROC_PIDTBSDINFO`) | yes (`/proc/<pid>/stat`) |
| Process of another user | identity unreadable | readable |
| Zombie | identity unreadable | identity readable, state `Z` |
| Reaped process | none | none |
| `ps -A -o pid=,ppid=,pgid=,uid=,stat=` | works | works |
| `exec` of a missing file | errno 2 through the second pipe, then exit 127 | the same |
| End of file on the first pipe | the launcher ends, nothing runs | the same |
| Second pipe on success | closed by `exec` | the same |
| `timeout` or `gtimeout` below the launcher | same group as without it, exit 124 | the same |
| Added start time of the launcher | about 0.04 s | about 0.03 s |

A program that only filters by a readable identity would treat a zombie differently on both systems. The group is therefore judged by the `stat` column: a zombie is not a member.

`xcodebuild -help` confirms these operand options: `-project`, `-workspace`, `-scheme`, `-target`, `-configuration`, `-xcconfig`, `-arch`, `-sdk` (operand optional), `-toolchain`, `-destination`, `-destination-timeout`, `-jobs`, `-derivedDataPath`, `-archivePath`, `-exportPath`, `-exportOptionsPlist`, `-resultBundlePath`, `-resultStreamPath`, `-resultBundleVersion`, `-clonedSourcePackagesDirPath`, `-packageCachePath`, `-testPlan`, `-xctestrun`, `-only-testing`, `-skip-testing`, `-testLanguage`, `-testRegion`, and these query forms: `-help`, `-usage`, `-license`, `-version`, `-list`, `-showsdks`, `-showdestinations`, `-showTestPlans`, `-showBuildSettings`, `-showBuildSettingsForIndex`, `-resolvePackageDependencies`. `-dry-run` (`-n`) is only in the manual page. `-exportArchive`, `-exportNotarizedApp` and `-create-xcframework` are separate modes. Blue checks the list against `xcodebuild -help` again.
