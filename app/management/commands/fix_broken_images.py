"""
Management command to find and fix broken image references in Entry model.

Usage:
    python manage.py fix_broken_images --dry-run  # Check what would be fixed
    python manage.py fix_broken_images             # Actually fix broken references
    python manage.py fix_broken_images --clear     # Clear broken image fields
"""
from django.core.management.base import BaseCommand
from django.conf import settings
from pathlib import Path
from app.models import Entry


class Command(BaseCommand):
    help = 'Find and fix broken image references in Entry model'

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Show what would be fixed without making changes',
        )
        parser.add_argument(
            '--clear',
            action='store_true',
            help='Clear image_upload field for broken references instead of just reporting',
        )

    def handle(self, *args, **options):
        dry_run = options['dry_run']
        clear_broken = options['clear']
        
        media_root = Path(settings.MEDIA_ROOT)
        entries_with_images = Entry.objects.exclude(image_upload='').exclude(image_upload__isnull=True)
        
        broken_count = 0
        fixed_count = 0
        
        self.stdout.write(self.style.SUCCESS(f'\nChecking {entries_with_images.count()} entries with images...\n'))
        
        for entry in entries_with_images:
            if not entry.image_upload:
                continue
                
            # Get the full path to the image file
            image_path = media_root / str(entry.image_upload)
            
            # Check if file exists
            if not image_path.exists():
                broken_count += 1
                self.stdout.write(
                    self.style.WARNING(
                        f'❌ Entry {entry.uuid} ({entry.title or "No title"}): '
                        f'File missing: {entry.image_upload}'
                    )
                )
                
                if clear_broken and not dry_run:
                    entry.image_upload = None
                    # Also clear content if it's an image type
                    if entry.content_type in [Entry.IMAGE_PNG, Entry.IMAGE_JPEG]:
                        entry.content = ''
                        entry.content_type = Entry.TEXT_PLAIN
                    entry.save(update_fields=['image_upload', 'content', 'content_type'])
                    fixed_count += 1
                    self.stdout.write(
                        self.style.SUCCESS(f'   ✓ Cleared broken image reference')
                    )
            else:
                self.stdout.write(
                    self.style.SUCCESS(
                        f'✓ Entry {entry.uuid}: Image exists at {entry.image_upload}'
                    )
                )
        
        # Summary
        self.stdout.write(self.style.SUCCESS(f'\n{"="*60}'))
        if dry_run:
            self.stdout.write(
                self.style.WARNING(
                    f'\nDRY RUN: Found {broken_count} entries with broken image references'
                )
            )
            self.stdout.write(
                self.style.SUCCESS(
                    'Run without --dry-run to clear broken references, or use --clear to fix them'
                )
            )
        elif clear_broken:
            self.stdout.write(
                self.style.SUCCESS(
                    f'\nFixed {fixed_count} entries by clearing broken image references'
                )
            )
            self.stdout.write(
                self.style.WARNING(
                    f'Found {broken_count} total broken references'
                )
            )
        else:
            self.stdout.write(
                self.style.WARNING(
                    f'\nFound {broken_count} entries with broken image references'
                )
            )
            self.stdout.write(
                self.style.SUCCESS(
                    'Use --clear to clear broken references, or --dry-run to preview changes'
                )
            )
