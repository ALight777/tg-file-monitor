import os
import tempfile
import unittest

from scripts.wait_for_cloudfs import cloudfs_mount_status, parse_mountinfo


class WaitForCloudfsTestCase(unittest.TestCase):
    def _status(self, mountinfo, path="/CloudNAS/115open", source="CloudFS"):
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as handle:
            handle.write(mountinfo)
            filename = handle.name
        try:
            return cloudfs_mount_status(
                path,
                mountinfo_path=filename,
                expected_source=source,
            )
        finally:
            os.unlink(filename)

    def test_accepts_live_clouddrive2_mountinfo_shape(self):
        mountinfo = (
            "311 28 0:58 / /CloudNAS/115open rw,relatime shared:174 "
            "- fuse CloudFS rw,user_id=0,group_id=0,allow_other\n"
        )

        ready, detail = self._status(mountinfo)

        self.assertTrue(ready)
        self.assertEqual(detail, "fuse/CloudFS")

    def test_rejects_bare_directory_under_parent_bind_mount(self):
        mountinfo = (
            "120 28 8:1 /CloudNAS /CloudNAS rw,relatime "
            "- ext4 /dev/sda1 rw\n"
        )

        ready, detail = self._status(mountinfo)

        self.assertFalse(ready)
        self.assertIn("not a separate mount", detail)

    def test_rejects_wrong_fuse_source(self):
        mountinfo = (
            "311 28 0:58 / /CloudNAS/115open rw,relatime "
            "- fuse OtherDrive rw\n"
        )

        ready, detail = self._status(mountinfo)

        self.assertFalse(ready)
        self.assertIn("fuse/OtherDrive", detail)

    def test_decodes_mountinfo_path_escapes(self):
        entries = list(
            parse_mountinfo(
                "311 28 0:58 / /CloudNAS/115\\040open rw,relatime "
                "- fuse CloudFS rw\n"
            )
        )

        self.assertEqual(entries[0].mount_point, "/CloudNAS/115 open")


if __name__ == "__main__":
    unittest.main()
