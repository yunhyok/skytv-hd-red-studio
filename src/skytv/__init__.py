"""SKYTV HD RED Studio - Windows 11 64-bit Korean Digital TV Application."""
__app_name__ = "SKYTV HD RED Studio"
__app_id__ = "yunhyok.SkyTvHdRedStudio"
__version__ = "1.1.0"
__publisher__ = "yunhyok"
# Named mutex held while the application runs. The installer (AppMutex in installer/skytv.iss)
# uses it to refuse installing/uninstalling over a running copy, e.g. during a recording.
__instance_mutex__ = "SkyTvHdRedStudio_Running"
