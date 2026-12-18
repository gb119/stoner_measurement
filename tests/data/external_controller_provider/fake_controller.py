"""A hardware-free controller, command and display shipped outside Stoner."""

from qtpy.QtWidgets import QWidget

from stoner_measurement.core.controller_providers import ControllerProvider, ControllerStatus
from stoner_measurement.plugins.command.base import CommandPlugin
from stoner_measurement.ui.plot_widget import PlotWidget
from stoner_measurement.ui.plotting.cartesian import CartesianDisplayFactory
from stoner_measurement.ui.plotting_bridge import CartesianPlotBridge

INSTANCE_ID = "fake_microscope"


class FakeController:
    """Track observable service calls and subscriptions for the integration test."""

    def __init__(self, settings):
        self.value = settings["value"]
        self.status = ControllerStatus(can_connect=True)
        self.status_subscribers = []
        self.views = set()
        self.safe_calls = 0
        self.shutdown_calls = 0

    def subscribe(self, status, _activity):
        self.status_subscribers.append(status)
        return lambda: self.status_subscribers.remove(status)

    def connect(self):
        self.status = ControllerStatus("connected", can_disconnect=True)
        for subscriber in self.status_subscribers:
            subscriber(self.status)

    def make_safe(self):
        self.safe_calls += 1

    def shutdown(self):
        assert not self.status_subscribers
        assert not self.views
        self.shutdown_calls += 1


class FakePanel(QWidget):
    """Subscribe only while open, while retaining the shared service reference."""

    def __init__(self, service, _context):
        super().__init__()
        self.service = service

    def showEvent(self, event):
        self.service.views.add(self)
        super().showEvent(event)

    def closeEvent(self, event):
        self.service.views.discard(self)
        super().closeEvent(event)


PROVIDER = ControllerProvider(
    provider_id="fake_controller.device",
    name="Fake controller",
    create_service=FakeController,
    create_panel=FakePanel,
    toolbar=True,
    status=lambda service: service.status,
    subscribe=lambda service, status, activity: service.subscribe(status, activity),
    connect=lambda service: service.connect(),
    make_safe=lambda service: service.make_safe(),
)


class ReadFakeController(CommandPlugin):
    """Use the same service from a no-argument, serializable sequence step."""

    @property
    def name(self):
        return "Read fake controller"

    def execute(self):
        self.service = self.sequence_engine.require_controller(INSTANCE_ID, FakeController)
        self.value = self.service.value


class FakeDisplay(CartesianPlotBridge):
    """Exercise optional lookup binding and display retirement."""

    service = None

    def bind_controller_context(self, context):
        self.service = context.require(INSTANCE_ID, FakeController)
        self.service.views.add(self)

    def close(self):
        if self.service is not None:
            self.service.views.discard(self)
        super().close()


class FakeDisplayFactory(CartesianDisplayFactory):
    factory_id = "fake-controller-display"
    name = "Fake controller display"

    def create(self, parent):
        return FakeDisplay(PlotWidget(parent), owns_widget=True)
