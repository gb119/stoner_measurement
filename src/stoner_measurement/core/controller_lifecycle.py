"""Keep legacy singleton access compatible with launcher-owned services."""


def controller_instance(engine_type, get_application, *, managed_by_host=False):
    """Get the singleton and give it at most one shutdown owner."""
    engine = engine_type._singleton
    if engine is None:
        engine = engine_type._singleton = engine_type()
        application = get_application()
        if application is not None:
            if engine.thread() != application.thread():
                engine.moveToThread(application.thread())
            if not managed_by_host:
                application.aboutToQuit.connect(engine.shutdown)
                engine._quit_hook = (application, engine.shutdown)
    if managed_by_host:
        remove_quit_hook(engine)
    return engine


def remove_quit_hook(engine):
    """Detach the standalone shutdown hook when ownership transfers or ends."""
    hook = getattr(engine, "_quit_hook", None)
    if hook is not None:
        application, shutdown = hook
        application.aboutToQuit.disconnect(shutdown)
        engine._quit_hook = None


def release_controller(engine):
    """Release the legacy reference after successful terminal cleanup."""
    remove_quit_hook(engine)
    if type(engine)._singleton is engine:
        type(engine)._singleton = None
