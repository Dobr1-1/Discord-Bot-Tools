import tempfile
import zipfile
from pathlib import Path

from core import analyze_python_text, analyze_source_path, is_newer_version, score_label


def test_detects_discord_py_commands():
    source = '''
import discord
from discord import app_commands
@bot.tree.command(name="hello")
async def hello(interaction):
    await interaction.response.send_message("hi")
@bot.command()
async def ping(ctx):
    await ctx.send("pong")
'''
    result = analyze_python_text(source)
    assert result.syntax_ok
    assert set(result.commands) == {"hello", "ping"}


def test_detects_disabled_marker():
    source = '''
@bot.command(enabled=False)
async def old(ctx):
    pass
@bot.tree.command()
async def active(interaction):
    await interaction.response.send_message("ok")
'''
    result = analyze_python_text(source)
    assert result.commands == ["old", "active"]
    assert result.inactive_commands == ["old"]


def test_syntax_error_is_critical():
    result = analyze_python_text("def broken(:\n pass")
    assert not result.syntax_ok
    assert result.score == 1
    assert score_label(1)[0] == "Критический"


def test_score_bands():
    assert score_label(20)[0] == "Почти критичный"
    assert score_label(60)[0] == "Нормально"
    assert score_label(90)[0] == "Хороший"


def test_version_compare():
    assert is_newer_version("v1.1.0", "1.0.9")
    assert not is_newer_version("1.0.0", "v1.0.0")


def test_analyze_zip():
    with tempfile.TemporaryDirectory() as tmp:
        archive_path = Path(tmp) / "bot.zip"
        with zipfile.ZipFile(archive_path, "w") as archive:
            archive.writestr("main.py", "@bot.command()\nasync def ping(ctx):\n await ctx.send('pong')\n")
            archive.writestr("readme.txt", "not python")
        result = analyze_source_path(archive_path)
        assert result["file_count"] == 1
        assert result["command_count"] == 1
        assert result["active_count"] == 1


def test_score_is_clamped_and_version_comparison_handles_prefix():
    assert score_label(0)[0] == "Критический"
    assert score_label(150)[0] == "Хороший"
    assert is_newer_version("v2.0", "1.99")


def test_analysis_handles_empty_archive():
    with tempfile.TemporaryDirectory() as tmp:
        archive_path = Path(tmp) / "empty.zip"
        with zipfile.ZipFile(archive_path, "w") as archive:
            archive.writestr("readme.txt", "no python")
        try:
            analyze_source_path(archive_path)
        except ValueError as exc:
            assert "не найдено" in str(exc)
        else:
            raise AssertionError("Expected empty Python archive to be rejected")


def test_score_bands_cover_all_scores_with_four_requested_labels():
    assert score_label(10)[0] == "Критический"
    assert score_label(35)[0] == "Почти критичный"
    assert score_label(60)[0] == "Нормально"
    assert score_label(75)[0] == "Нормально"
    assert score_label(95)[0] == "Хороший"


def test_detects_hardcoded_secret_and_unsafe_eval():
    source = '''
import os
TOKEN = "super-secret-value"
@bot.command()
async def ping(ctx):
    eval("1 + 1")
    await ctx.send("ok")
'''
    result = analyze_python_text(source)
    assert any("секрет прямо в коде" in issue for issue in result.issues)
    assert any("eval" in issue for issue in result.issues)
    assert result.score < 100


def test_detects_missing_message_content_intent():
    source = '''
import discord
from discord.ext import commands
bot = commands.Bot(command_prefix="!", intents=discord.Intents.default())
@bot.event
async def on_message(message):
    print(message.content)
'''
    result = analyze_python_text(source)
    assert any("MESSAGE CONTENT INTENT" in issue for issue in result.issues)


def test_detects_interaction_without_defer_for_long_operation():
    source = '''
import requests
@bot.tree.command()
async def lookup(interaction):
    requests.get("https://example.com")
    await interaction.response.send_message("done")
'''
    result = analyze_python_text(source)
    assert any("без defer" in issue for issue in result.issues)


def test_zip_analyzer_reads_requirements_and_checks_dependencies():
    with tempfile.TemporaryDirectory() as tmp:
        archive_path = Path(tmp) / "project.zip"
        with zipfile.ZipFile(archive_path, "w") as archive:
            archive.writestr("main.py", "import discord\n@bot.command()\nasync def ping(ctx):\n await ctx.send('pong')\n")
            archive.writestr("requirements.txt", "requests>=2.31\n")
        result = analyze_source_path(archive_path)
        assert result["requirements_found"] is True
        assert any("discord" in issue.lower() for issue in result["issues"])


def test_login_is_required_until_oauth_success():
    from core import login_required
    assert login_required(False) is True
    assert login_required(True) is False
