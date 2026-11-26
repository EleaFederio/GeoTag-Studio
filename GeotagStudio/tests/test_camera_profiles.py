"""Camera profile catalog, detection, and custom profile persistence tests."""

from __future__ import annotations

import unittest

from app.camera_profiles import (
    CameraProfile,
    builtin_profiles,
    custom_profiles_from_json,
    custom_profiles_to_json,
    detect_camera_profile,
    normalize_camera_formats,
)


class CameraProfileTests(unittest.TestCase):
    def test_builtin_profiles_cover_requested_camera_families(self) -> None:
        names = {(profile.manufacturer, profile.model) for profile in builtin_profiles()}
        self.assertIn(("Sony", "A7 III"), names)
        self.assertIn(("Sony", "A7 IV"), names)
        self.assertIn(("Sony", "A7R series"), names)
        self.assertIn(("Sony", "A6400"), names)
        self.assertIn(("Sony", "A6700"), names)
        for manufacturer in ("Canon", "Nikon", "Fujifilm", "Panasonic", "Olympus"):
            self.assertTrue(any(profile.manufacturer == manufacturer for profile in builtin_profiles()))

    def test_detects_specific_sony_models_and_manufacturer_fallbacks(self) -> None:
        self.assertEqual(detect_camera_profile("Sony", "ILCE-7M3").profile_id, "sony-a7m3")
        self.assertEqual(detect_camera_profile("SONY", "ILCE-7M4").profile_id, "sony-a7m4")
        self.assertEqual(detect_camera_profile("Sony", "ILCE-7RM5").profile_id, "sony-a7r")
        self.assertEqual(detect_camera_profile("Sony", "ILCE-6700").profile_id, "sony-a6700")
        self.assertEqual(detect_camera_profile("Canon", "EOS R5").profile_id, "canon")
        self.assertIsNone(detect_camera_profile("Unknown", "Camera Model"))

    def test_custom_profiles_round_trip_and_match_aliases(self) -> None:
        profile = CameraProfile("custom-1", "Example", "Mirrorless 1", ("EX-1",), ("exr",), True)
        loaded = custom_profiles_from_json(custom_profiles_to_json([profile]))
        self.assertEqual(loaded, (CameraProfile("custom-1", "Example", "Mirrorless 1", ("EX-1",), ("EXR",), True),))
        self.assertEqual(detect_camera_profile("Example Imaging", "EX-1", loaded), loaded[0])

    def test_application_formats_are_reported_without_claiming_camera_raw_support(self) -> None:
        sony = next(profile for profile in builtin_profiles() if profile.profile_id == "sony-a7m3")
        canon = next(profile for profile in builtin_profiles() if profile.profile_id == "canon")
        self.assertIn(".arw", sony.application_formats)
        self.assertIn(".dng", sony.application_formats)
        self.assertNotIn(".cr3", canon.application_formats)
        self.assertEqual(canon.camera_raw_formats, ("CR2", "CR3"))

    def test_custom_format_entry_is_normalized(self) -> None:
        self.assertEqual(normalize_camera_formats(" cr3, .nef;RAF "), ("CR3", "NEF", "RAF"))


if __name__ == "__main__":
    unittest.main()
