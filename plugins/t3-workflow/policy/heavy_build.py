"""Recognize heavy builds: Xcode packaging and Release work, and the two policy pattern lists.

The result only describes a command. `policy/test_gate.py` decides what it costs and who may run it.
"""
from collections import namedtuple
import os
import re

from policy import invocation_error

XCODE, HEAVY_PATTERN, RELEASE_PATTERN = "xcode", "heavy-pattern", "release-pattern"

# `reason` is None or one of the three above. `xcode` is the reading of an xcodebuild command, else None.
Heavy = namedtuple("Heavy", "reason xcode")
# `is_test` tells whether an explicit test action runs tests, and `only_testing` has the values of -only-testing.
Xcode = namedtuple("Xcode", "is_heavy is_test only_testing")

# How a refusal names the reason.
LABELS = {
    XCODE: "Xcode archive, export or Release work",
    HEAVY_PATTERN: "heavyBuildPatterns",
    RELEASE_PATTERN: "releaseBuildPatterns",
}

# All names are lower case, because Xcode words are compared without their letter case.
# The words after these options are values, never an action or a flag. `xcodebuild -help` and its manual list them.
OPERAND_OPTIONS = frozenset("""
    -project -target -workspace -scheme -configuration -xcconfig -arch -sdk -toolchain -destination
    -destination-timeout -jobs -maximum-concurrent-test-device-destinations
    -maximum-concurrent-test-simulator-destinations -parallel-testing-enabled -parallel-testing-worker-count
    -maximum-parallel-testing-workers -convert-project -find-executable -find-library -enableaddresssanitizer
    -enablethreadsanitizer -enableundefinedbehaviorsanitizer -resultbundlepath -resultstreampath
    -resultbundleversion -clonedsourcepackagesdirpath -deriveddatapath -archivepath -exportoptionsplist
    -enablecodecoverage -enablecodesizeprofile -codesizeprofileoutputdir -exportpath -localizationpath
    -exportlanguage -defaultlanguage -xctestrun -testproductspath -enableperformancetestsdiagnostics -testplan
    -only-testing -skip-testing -test-timeouts-enabled -default-test-execution-time-allowance
    -maximum-test-execution-time-allowance -test-iterations -test-repetition-relaunch-enabled
    -only-test-configuration -skip-test-configuration -collect-test-diagnostics -testlanguage -testregion
    -test-enumeration-style -test-enumeration-format -test-enumeration-output-path -packagecachepath
    -packageauthorizationprovider -defaultpackageregistryurl -packagedependencyscmtoregistrytransformation
    -packagefingerprintpolicy -packagesigningentitypolicy -authenticationkeypath -authenticationkeyid
    -authenticationkeyissuerid -scmprovider -platform -osversion -modelcode -architecture -importpath
    -downloadplatform -importplatform -downloadcomponent -importcomponent -deletecomponent -showcomponent
    -buildversion -architecturevariant -archive -framework -library -headers -debug-symbols -output
""".split())
# Xcode answers these and ends, or only prints what it would do.
QUERY_FLAGS = frozenset("""
    -help --help -h -usage -license -version --version -list -showsdks -showdestinations -showtestplans
    -showbuildsettings -showbuildsettingsforindex -checkfirstlaunchstatus -find-executable -find-library
    -showcomponent -dry-run -n
""".split())
# With one of these, a command without an action does not build.
OTHER_MODES = frozenset("""
    -exportnotarizedapp -exportlocalizations -importlocalizations -resolvepackagedependencies -create-xcframework
    -downloadplatform -downloadallplatforms -importplatform -downloadcomponent -importcomponent -deletecomponent
    -runfirstlaunch -convert-project -preparedevicesupport
""".split())
TEST_ACTIONS = frozenset({"test", "test-without-building"})
# With one of these, a test action runs no test. -enumerate-tests builds and only lists the tests.
NO_TEST_MODES = OTHER_MODES | {"-exportarchive", "-enumerate-tests"}
BUILD_ACTIONS = TEST_ACTIONS | {"build", "build-for-testing", "analyze", "docbuild", "install"}
LIGHT_ACTIONS = frozenset({"clean", "installsrc"})
ACTIONS = BUILD_ACTIONS | LIGHT_ACTIONS | {"archive"}


def is_release(configuration):
    """`release` must be a whole component of the name, so `Release-Prod` counts and `Prerelease` does not."""
    return "release" in re.split(r"[\s._-]+", configuration.strip("\"'").lower())


def _recognize_xcodebuild(words):
    """The Xcode reading of the arguments of xcodebuild. The value of an option is never an action or a flag."""
    actions, flags, configurations, only_testing = set(), set(), [], []
    index = 0
    while index < len(words):
        word, name = words[index], words[index].lower()
        index += 1
        if name in OPERAND_OPTIONS:
            flags.add(name)
            # The value of -sdk is optional, so a following option is not its value.
            if index < len(words) and not (name == "-sdk" and words[index].startswith("-")):
                if name == "-configuration":
                    configurations.append(words[index])
                elif name == "-only-testing":
                    only_testing.append(words[index].strip())
                index += 1
        elif name.startswith("-configuration=") or word.startswith("CONFIGURATION="):
            configurations.append(word.split("=", 1)[1])
        elif name.startswith("-only-testing:"):
            only_testing.append(word.split(":", 1)[1].strip())
        elif name.startswith("-"):
            flags.add(name)
        elif name in ACTIONS:
            actions.add(name)
    if flags & QUERY_FLAGS:
        return Xcode(False, False, ())
    # Without an action, Xcode builds.
    builds = actions & BUILD_ACTIONS or not actions and not flags & OTHER_MODES
    is_heavy = ("archive" in actions or "-exportarchive" in flags
                or bool(builds) and any(map(is_release, configurations)))
    is_test = bool(actions & TEST_ACTIONS) and not flags & NO_TEST_MODES
    return Xcode(is_heavy, is_test, tuple(filter(None, only_testing)))


def recognize(raw_segment, tokens, policy):
    """Describe one command. `tokens` are its words, with or without wrappers such as env, xcrun and timeout."""
    _cwd, _env, words, aborted = invocation_error.peel_command_wrappers(tokens, peel_xcrun_exec_flags=True)
    if aborted or not words:
        words = list(tokens)
    xcode = None
    if words and os.path.basename(words[0]).lower() == "xcodebuild":
        xcode = _recognize_xcodebuild(words[1:])
    texts = (raw_segment, " ".join(words))
    for reason, key in ((RELEASE_PATTERN, "releaseBuildPatterns"), (HEAVY_PATTERN, "heavyBuildPatterns")):
        if any(re.search(pattern, text) for pattern in policy.get(key) or () for text in texts):
            return Heavy(reason, xcode)
    return Heavy(XCODE if xcode and xcode.is_heavy else None, xcode)
