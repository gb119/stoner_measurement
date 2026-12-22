"""Resolve saved plugin class names through extension entry points."""

from collections import defaultdict
from functools import cache
from importlib import import_module
from importlib.metadata import entry_points


@cache
def _registered_aliases() -> dict[str, set[str]]:
    """Read legacy class mappings from installed package metadata once per process."""
    aliases = defaultdict(set)
    for entry in entry_points(group="stoner_measurement.plugin_aliases"):
        aliases[entry.name].add(entry.value)
    return dict(aliases)


def load_saved_plugin_class(class_path: str, instance_name: str | None = None) -> type:
    """Import the concrete class for a saved plugin step.

    Args:
        class_path (str):
            Saved class identifier in ``module:ClassName`` form.
        instance_name (str | None):
            Saved step name used in load errors.

    Returns:
        (type):
            The saved plugin class or its registered replacement.

    Raises:
        ImportError:
            If the class is unavailable or extensions disagree on its replacement.
    """
    replacements = _registered_aliases().get(class_path.replace(":", "."), ())
    step = f"sequence step {instance_name!r}" if instance_name else "sequence step"
    if len(replacements) > 1:
        choices = ", ".join(sorted(replacements))
        raise ImportError(
            f"Cannot load {step} ({class_path}). Extensions register conflicting aliases: {choices}."
        )

    module_name, class_name = next(iter(replacements), class_path).rsplit(":", 1)
    message = (
        f"Cannot load {step} ({class_path}). Check that the extension providing this plugin is installed."
    )
    try:
        module = import_module(module_name)
        return getattr(module, class_name)
    except ModuleNotFoundError as exc:
        raise ModuleNotFoundError(f"{message} {exc}", name=exc.name) from exc
    except (ImportError, AttributeError) as exc:
        raise ImportError(f"{message} {exc}") from exc
