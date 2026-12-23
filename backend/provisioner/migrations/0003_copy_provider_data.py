from django.db import migrations


def copy_provider_data(apps, schema_editor):
    """Map the old single `provider` / `username` / `repo_url` onto the new fields."""
    Course = apps.get_model("provisioner", "Course")
    Submission = apps.get_model("provisioner", "Submission")
    for course in Course.objects.all():
        course.use_github = course.provider == "github"
        course.use_gitlab = course.provider == "gitlab"
        course.save(update_fields=["use_github", "use_gitlab"])
    for sub in Submission.objects.select_related("course"):
        if sub.course.provider == "gitlab":
            sub.gitlab_username, sub.gitlab_repo_url = sub.username, sub.repo_url
        else:
            sub.github_username, sub.github_repo_url = sub.username, sub.repo_url
        sub.save(
            update_fields=[
                "github_username", "gitlab_username", "github_repo_url", "gitlab_repo_url"
            ]
        )



class Migration(migrations.Migration):

    dependencies = [
        ('provisioner', '0002_github_and_gitlab'),
    ]

    operations = [
        migrations.RunPython(copy_provider_data, migrations.RunPython.noop),
    ]
