"""Stage the Start menu metadata and the existing application icon."""

from pathlib import Path
from shutil import copyfile
from sys import prefix

menu = Path(prefix) / "Menu"
menu.mkdir(exist_ok=True)
metadata = Path(__file__).with_name("stoner_measurement.json")
icon = Path("src/stoner_measurement/conf/resources/StonerLogo2.ico")
copyfile(metadata, menu / metadata.name)
copyfile(icon, menu / icon.name)
