"""Labels for text that follows the available layout width."""

from qtpy.QtWidgets import QLabel, QSizePolicy, QWidget


class WrappingLabel(QLabel):
    """Wrap text without using it to determine the parent layout's width."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setWordWrap(True)
        policy = self.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        self.setSizePolicy(policy)
