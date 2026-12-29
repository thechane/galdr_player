"""Verify public player preparation against the pinned upstream checkout."""
from pathlib import Path
import tempfile
import unittest

from tools.prepare_player_source import prepare_source

ROOT = Path(__file__).resolve().parents[1]
DISTRO_URL = 'https://downloads.specnext.com/distro/26.11a/sn-emulator-26.11a.zip'


class PlayerSourceTests(unittest.TestCase):
    def test_prepared_player_uses_upstream_downloader(self):
        """Verify GALDR selects the official distro while retaining both upstream download backends."""
        with tempfile.TemporaryDirectory() as work:
            source = prepare_source(ROOT / 'third_party/jnext', Path(work) / 'prepared')
            frontend = (source / 'src/galdr_player.cpp').read_text()
            provisioner = (source / 'src/core/sdcard_provisioner.cpp').read_text()
            self.assertIn(f'options.distro_url = "{DISTRO_URL}";', frontend)
            self.assertIn('sdcard::provision_sd_card(options)', frontend)
            self.assertIn('!opts.distro_url.empty() ? opts.distro_url', provisioner)
            self.assertIn('download(distro_url, zip_tmp, opts.progress, err)', provisioner)
            for backend in ('curl', 'win'):
                path = Path('src/core') / f'sdcard_provisioner_net_{backend}.cpp'
                self.assertEqual((source / path).read_bytes(), (ROOT / 'third_party/jnext' / path).read_bytes())
            self.assertFalse((source / 'roms/nextboot.rom').exists())


if __name__ == '__main__':
    unittest.main()
