#!/usr/bin/env python3
"""MainActivity: reload the keys once before showing "Encryption keys are missing" (build 288).

The dialog showed at some app starts (often when the Claude Lab restarted Eden) while prod.keys was
present and games decrypted. The check reads KeyManager's keys as loaded at its first use; if that
use came before the keys file could be read, the check saw no keys although they are there. Now a
failed check reloads the keys (NativeLibrary.reloadKeys) and checks again; the dialog shows only if
they are still missing. Both outcomes are logged ("Keys check: ...").
"""
from pathlib import Path
import sys

path = (Path(sys.argv[1]).resolve() /
        "src/android/app/src/main/java/io/github/zortos293/lichii/ui/main/MainActivity.kt")
text = path.read_text()
old = '''    private fun checkKeys() {
        if (!NativeLibrary.areKeysPresent()) {
            MessageDialogFragment.newInstance('''
new = '''    private fun checkKeys() {
        if (!NativeLibrary.areKeysPresent()) {
            // NX2 (apply-nx2-keys-check-retry.py): the keys may have been read before they were
            // reachable; read them again before telling the player they are missing.
            val reloaded = runCatching { NativeLibrary.reloadKeys() }.getOrDefault(false)
            val present = NativeLibrary.areKeysPresent()
            io.github.zortos293.lichii.utils.Log.info(
                "[NX2] Keys check: missing at first, reload " + (if (reloaded) "loaded keys" else "found none") +
                    ", now " + (if (present) "present (no dialog)" else "still missing (dialog)"))
            if (present) return
            MessageDialogFragment.newInstance('''
if text.count(old) != 1:
    sys.exit(f"keys-check-retry: expected 1 match, found {text.count(old)}")
path.write_text(text.replace(old, new))
print("keys check retry applied")
