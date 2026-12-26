# Design Review Ledger (t3-tri-plan)

- **PRD Lineage**: `3abce7a2ce604a9b093e5ba3df9d22e49ca2a83da45c3a0e030288fa7a68f5e7`
- **Effective PRD**: `3abce7a2ce604a9b093e5ba3df9d22e49ca2a83da45c3a0e030288fa7a68f5e7`
- **Dirty Since Step-Back**: `0` / `3`
- **Step-Backs Done**: `0` / `1`
- **Clean Streak**: `2`

## Rounds

- **Round 1** (`full` / `initial-full`): verdict=`clean`, design=`9ff22f64448bc264d95d36cca2cd3ddd40adf4b6f5a9d33543713d8c113b848d`, prd=`3abce7a2ce604a9b093e5ba3df9d22e49ca2a83da45c3a0e030288fa7a68f5e7`
- **Round 2** (`full` / `confirmation-full`): verdict=`clean`, design=`9ff22f64448bc264d95d36cca2cd3ddd40adf4b6f5a9d33543713d8c113b848d`, prd=`3abce7a2ce604a9b093e5ba3df9d22e49ca2a83da45c3a0e030288fa7a68f5e7`

## Classes

### D1 [SHOULD_FIX] — Retry-path tests omit owner and file-type refusals
- **Status**: `disposed` | **Disposition**: `moved-to-implement`
- **Resolution stage**: `implementation`
- **Rounds Seen**: 1
- **Pattern**: T4 exercises descriptor validation after ENOENT with a group-accessible regular file. T8 exercises foreign-owner and non-regular descriptors only on the first attempt. The matrix would miss a regression that skips the owner or regular-file check specifically after a retry, violating R3 and I-5.
- **Disposition Note**: Guard I-5 through Directory.lock() by asserting two identical opens, UnsafeLocation, descriptor closure, and no flock acquisition or critical-section entry for each invalid descriptor.

### D2 [OPTIONAL] — R6 audit record omits the other descriptor-relative create operations in location.py
- **Status**: `optional` | **Disposition**: `optional-noted`
- **Resolution stage**: `advisory`
- **Rounds Seen**: 1
- **Pattern**: The table classifies os.open and sysopen calls only. The defect depends on creating a name relative to a directory descriptor, and Directory and _open_child also create names that way through mkdir, link and rename. R6 asks for the audit result of sibling lock and create paths, so the record does not show that these were considered. Two exclusive shell temporary creates are also missing. No runtime failure results, because all of these paths are unaffected.

## Implementation checks

- [ ] D1 [SHOULD_FIX] {"entrypoint":"Directory.lock() exercised by LocationTest in plugins/t3-workflow/tests/test_standing_store.py","expected":"Each subtest raises UnsafeLocation after exactly two opens, closes the returned descriptor, and reaches neither flock nor the context body.","invariant":"I-5 requires every successfully opened lock descriptor to pass owner, regular-file, and private-mode checks before flock, regardless of attempt number.","scenario":"Inject ENOENT on the first target open. On the identical second open, exercise a group-accessible regular file, a private regular file with a simulated foreign owner, and a private FIFO in separate subtests."}
