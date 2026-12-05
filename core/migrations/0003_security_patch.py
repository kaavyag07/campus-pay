from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('core', '0002_roles_and_marketplace_listing')]

    operations = [
        migrations.AlterField(model_name='emailotp', name='code', field=models.CharField(max_length=128)),
        migrations.AddField(model_name='emailotp', name='attempts', field=models.PositiveSmallIntegerField(default=0)),
        migrations.AlterField(model_name='marketplacelisting', name='photo_url', field=models.CharField(blank=True, max_length=500)),
        migrations.AddIndex(model_name='emailotp', index=models.Index(fields=['account', 'purpose', '-created_at'], name='core_emailot_account__a5c3a4_idx')),
        migrations.AddIndex(model_name='marketplacelisting', index=models.Index(fields=['moderation_status', '-created_at'], name='core_market_moderati_4fae52_idx')),
        migrations.AddIndex(model_name='marketplacelisting', index=models.Index(fields=['seller', '-created_at'], name='core_market_seller_i_0e2b70_idx')),
        migrations.CreateModel(
            name='ModerationLog',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('decision', models.CharField(max_length=16)),
                ('previous_status', models.CharField(max_length=16)),
                ('notes', models.TextField(blank=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('admin', models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='moderation_actions', to='core.studentaccount')),
                ('listing', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='moderation_log', to='core.marketplacelisting')),
            ],
            options={'ordering': ['-created_at']},
        ),
    ]

