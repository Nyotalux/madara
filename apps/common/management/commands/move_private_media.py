"""Déplace les fichiers médicaux de ``MEDIA_ROOT`` vers ``PRIVATE_MEDIA_ROOT``."""

from __future__ import annotations

import shutil
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.common.private_files import PRIVATE_FOLDERS


class Command(BaseCommand):
    help = (
        "Déplace les pièces médicales hors du dossier média public. "
        "Relançable sans risque : aucun fichier n'est écrasé."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true", help="Compte les fichiers sans déplacer."
        )

    def handle(self, *args, dry_run=False, **options):
        source_root = Path(settings.MEDIA_ROOT)
        target_root = Path(settings.PRIVATE_MEDIA_ROOT)
        moved, conflicts = 0, []
        for folder in PRIVATE_FOLDERS:
            for source in sorted((source_root / folder).rglob("*")):
                if not source.is_file():
                    continue
                target = target_root / source.relative_to(source_root)
                if target.exists():
                    conflicts.append(source)
                    continue
                if not dry_run:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(source, target)
                moved += 1

        label = "à déplacer" if dry_run else "déplacés"
        self.stdout.write(f"Fichiers {label} : {moved} ({source_root} → {target_root}).")
        if conflicts:
            names = "\n".join(f"  {path}" for path in conflicts)
            raise CommandError(
                "Déjà présents à destination, laissés dans le dossier public "
                f"(à vérifier à la main) :\n{names}"
            )
