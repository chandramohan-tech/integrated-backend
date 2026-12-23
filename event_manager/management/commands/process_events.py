import time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from event_manager.adapters import configured_destination_names
from event_manager.processor import (
    outbound_delivery_enabled,
    process_pending_events,
    recover_stale_processing,
)


class Command(BaseCommand):
    help = 'Process queued integration events in a separate worker process.'

    def add_arguments(self, parser):
        parser.add_argument('--once', action='store_true', help='Process one batch and exit.')
        parser.add_argument('--poll-interval', type=float, default=2.0)
        parser.add_argument('--batch-size', type=int, default=10)

    def handle(self, *args, **options):
        if not outbound_delivery_enabled():
            raise CommandError(
                'Event delivery is disabled. Configure verified destination adapters, '
                'then enable both ENABLE_EVENT_DELIVERY and ENABLE_EXTERNAL_APPLICATION_APIS.'
            )
        if not configured_destination_names():
            raise CommandError(
                'No verified destination adapters are implemented. Events remain queued until '
                'vendor API documentation is available and the adapters are configured.'
            )
        if options['poll_interval'] <= 0:
            raise CommandError('--poll-interval must be greater than zero.')
        if not 1 <= options['batch_size'] <= 100:
            raise CommandError('--batch-size must be between 1 and 100.')
        if settings.EVENT_PROCESSING_LEASE_SECONDS < 1:
            raise CommandError('EVENT_PROCESSING_LEASE_SECONDS must be positive.')

        self.stdout.write(self.style.WARNING(
            'Worker is enabled, but the built-in destination adapters remain unconfigured '
            'until verified API documentation is implemented.'
        ))
        while True:
            recovered = recover_stale_processing()
            results = process_pending_events(batch_size=options['batch_size'])
            if recovered or results:
                status_counts = {}
                for result in results:
                    status_counts[result.status] = status_counts.get(result.status, 0) + 1
                self.stdout.write(
                    f'Recovered {recovered} stale event(s); processed {len(results)} '
                    f'event(s): {status_counts}.'
                )
            if options['once']:
                break
            time.sleep(options['poll_interval'])
