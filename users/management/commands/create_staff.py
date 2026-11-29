"""Create (or promote) a staff account for the staff portal.

    python manage.py create_staff staff@enhancefund.com --phone 5550001111 --password "S3cure!pass" --name "Alex Admin"
"""
from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand, CommandError

from staff.models import Staff
from users.models import User


class Command(BaseCommand):
    help = "Create or promote a staff user (Staff group, no onboarding steps)."

    def add_arguments(self, parser):
        parser.add_argument("email")
        parser.add_argument("--password", help="Required when creating a new user")
        parser.add_argument("--phone", help="Required when creating a new user")
        parser.add_argument("--name", default="", help='"First Last"')
        parser.add_argument("--staff-role", default="analyst", choices=["admin", "support", "analyst"])

    def handle(self, *args, **opts):
        user = User.objects.filter(email=opts["email"]).first()
        first, _, last = opts["name"].partition(" ")
        if user is None:
            if not opts["password"] or not opts["phone"]:
                raise CommandError("--password and --phone are required for a new user")
            user = User.objects.create_user(email=opts["email"], phone_number=opts["phone"],
                                            password=opts["password"], first_name=first or None,
                                            last_name=last or None)
            action = "Created"
        else:
            if opts["password"]:
                user.set_password(opts["password"])
            action = "Promoted"

        user.role = "staff"
        user.checklist = []  # skip borrower/investor onboarding screens
        user.save()
        user.groups.add(Group.objects.get_or_create(name="Staff")[0])
        Staff.objects.update_or_create(staff=user, defaults={"role": opts["staff_role"]})
        self.stdout.write(self.style.SUCCESS(f"{action} staff user {user.email}"))
