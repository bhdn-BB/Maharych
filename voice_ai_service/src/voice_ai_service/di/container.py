"""Build the process-wide dishka container."""
from dishka import AsyncContainer, Provider, make_async_container

from voice_ai_service.core.config import Settings
from voice_ai_service.di.providers import app_providers


def make_container(settings: Settings, *extra: Provider) -> AsyncContainer:
    return make_async_container(*app_providers(), *extra, context={Settings: settings})
