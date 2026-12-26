from __future__ import annotations

import textwrap

WINDOWS_RAR_HELP = textwrap.dedent("""
                To write to CBR/RAR archives,
                you will need to have the tools from
                [WINRar](http://www.win-rar.com/download.html)
                installed. (ComicTagger only uses the command-line rar tool.)

                A restart is needed for a new path to take effect.
                """)

LINUX_RAR_HELP = textwrap.dedent("""
                To write to CBR/RAR archives,
                you will need to have the shareware rar tool from RARLab installed.
                Your package manager should have rar (e.g. "apt-get install rar"). If not, download it
                from [RARLab](https://www.rarlab.com/download.htm),
                and install in your path.

                A restart is needed for a new path to take effect.
                """)

MAC_RAR_HELP = textwrap.dedent("""
                To write to CBR/RAR archives, you will need the rar tool from RARLab.
                Homebrew no longer installs it.

                1. Download RAR for macOS from [RARLab](https://www.rarlab.com/download.htm) and unpack it.
                2. RARLab doesn't have Apple check the tool, so macOS blocks a downloaded copy.
                If you trust it, unblock it and move it into place in Terminal:

                ```bash
                cd ~/Downloads/rar
                xattr -c rar
                mv rar /opt/homebrew/bin/
                ```

                You can keep it in another folder if you choose it in Preferences → RAR Tools.

                A restart is needed for a new path to take effect.
                """)
