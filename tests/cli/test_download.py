# ruff: noqa: SIM115
from __future__ import annotations

import os
from pathlib import Path
from textwrap import dedent
from typing import TYPE_CHECKING, Any

import pytest
from tests.conftest import ensure

from subliminal.cli import generate_default_config
from subliminal.cli.cli import subliminal as subliminal_cli
from subliminal.exceptions import DiscardingError

if TYPE_CHECKING:
    from tests.conftest import CliRunner

    from subliminal.extensions import RegistrableExtensionManager


# Core test
pytestmark = [
    pytest.mark.core,
    pytest.mark.usefixtures('provider_manager'),
    pytest.mark.usefixtures('disabled_providers'),
    pytest.mark.usefixtures('refiner_manager'),
]


def test_cli_download_wrong_language(cli_runner: CliRunner) -> None:
    video_name = 'Marvels.Agents.of.S.H.I.E.L.D.S02E06.720p.HDTV.x264-KILLERS.mkv'

    with cli_runner.isolated_filesystem():
        result = cli_runner.run(subliminal_cli, ['download', '-l', 'zzz', '-p', 'podnapisi', video_name])

        assert result.exit_code > 0


def test_cli_download_guessing_error(cli_runner: CliRunner) -> None:
    video_name = '1x1.mkv'

    with cli_runner.isolated_filesystem():
        # Need --verbose for the message to appear
        result = cli_runner.run(subliminal_cli, ['download', '-l', 'en', '--verbose', '-p', 'podnapisi', video_name])

        assert result.exit_code == 1
        assert 'Insufficient data to process the guess' in result.out


def test_cli_download_age(cli_runner: CliRunner) -> None:
    video_name = 'Marvels.Agents.of.S.H.I.E.L.D.S02E06.720p.HDTV.x264-KILLERS.mkv'

    with cli_runner.isolated_filesystem():
        # Wrong age
        result = cli_runner.run(
            subliminal_cli,
            ['download', '-l', 'en', '--age', '1h2y', '-p', 'podnapisi', video_name],
        )

        assert result.exit_code > 0

        # Right age
        result = cli_runner.run(
            subliminal_cli,
            ['download', '-l', 'en', '--age', '3w6h', '-p', 'podnapisi', video_name],
        )

        assert result.exit_code == 0


def test_cli_download_debug(cli_runner: CliRunner) -> None:
    video_name = 'Marvels.Agents.of.S.H.I.E.L.D.S02E06.720p.HDTV.x264-KILLERS.mkv'

    with cli_runner.isolated_filesystem():
        result = cli_runner.run(subliminal_cli, ['--debug', 'download', '-l', 'en', '-p', 'podnapisi', video_name])

        assert result.exit_code == 0
        assert 'DEBUG' in result.err


def test_cli_download_logfile(cli_runner: CliRunner) -> None:
    video_name = 'Marvels.Agents.of.S.H.I.E.L.D.S02E06.720p.HDTV.x264-KILLERS.mkv'

    logfile = 'subliminal.log'
    with cli_runner.isolated_filesystem() as td:
        result = cli_runner.run(
            subliminal_cli,
            ['--logfile', logfile, 'download', '-l', 'en', '-p', 'podnapisi', video_name],
        )

        assert result.exit_code == 0
        # collect files recursively
        files = [os.fspath(p.relative_to(td)) for p in Path(td).rglob('*')]
        assert logfile in files

        log_content = open(logfile).read()
        assert 'DEBUG' in log_content


@pytest.mark.parametrize('count', [0, 1, 2])
@pytest.mark.parametrize('video_type', ['movie', 'episode'])
def test_cli_download_verbose(cli_runner: CliRunner, count: int, video_type: str) -> None:
    if video_type == 'episode':
        video_name = 'Marvels.Agents.of.S.H.I.E.L.D.S02E06.720p.HDTV.x264-KILLERS.mkv'
    else:  # elif video_type == 'movie':
        video_name = os.path.join('Man of Steel (2013)', 'man.of.steel.2013.720p.bluray.x264-felony.mkv')

    with cli_runner.isolated_filesystem():
        # Ensure that the file exists, otherwise the movie errors
        ensure(video_name)
        cli_args = ['download', '-l', 'en', '-p', 'podnapisi', video_name]
        if count:
            # Add verbose flag
            cli_args.append(f'-{"v" * count}')
        result = cli_runner.run(subliminal_cli, cli_args)

        assert result.exit_code == 0
        if count > 0:
            assert '1 subtitle downloaded' in result.out
        else:
            assert '1 subtitle downloaded' not in result.out
        if count > 1:
            assert 'English subtitle from podnapisi' in result.out
        else:
            assert 'English subtitle from podnapisi' not in result.out


def test_cli_download_no_provider(cli_runner: CliRunner) -> None:
    video_name = 'Marvels.Agents.of.S.H.I.E.L.D.S02E06.720p.HDTV.x264-KILLERS.mkv'

    with cli_runner.isolated_filesystem():
        result = cli_runner.run(
            subliminal_cli,
            ['download', '-vv', '-l', 'en', '-p', 'podnapisi', '-P', 'podnapisi', video_name],
        )

        assert result.exit_code == 1
        assert 'No provider was selected to download subtitles.' in result.out


def test_cli_download_failed_providers(
    cli_runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    provider_manager: RegistrableExtensionManager,
) -> None:
    """The warning names each provider that had an error, discarded or not."""
    video_name = 'Marvels.Agents.of.S.H.I.E.L.D.S02E06.720p.HDTV.x264-KILLERS.mkv'

    def raise_unexpected_error(self: Any, video: Any, languages: Any) -> None:
        raise KeyError('id')

    def raise_discarding_error(self: Any, video: Any, languages: Any) -> None:
        raise DiscardingError

    monkeypatch.setattr(provider_manager['podnapisi'].plugin, 'list_subtitles', raise_unexpected_error)
    monkeypatch.setattr(provider_manager['tvsubtitles'].plugin, 'list_subtitles', raise_discarding_error)

    with cli_runner.isolated_filesystem():
        result = cli_runner.run(
            subliminal_cli,
            ['download', '-l', 'en', '-p', 'podnapisi', '-p', 'tvsubtitles', video_name],
        )

        assert result.exit_code == 1
        assert 'These providers had an error and found no subtitles: podnapisi, tvsubtitles.' in result.out


def test_cli_download(cli_runner: CliRunner) -> None:
    video_name = 'Marvels.Agents.of.S.H.I.E.L.D.S02E06.720p.HDTV.x264-KILLERS.mkv'

    with cli_runner.isolated_filesystem() as td:
        result = cli_runner.run(subliminal_cli, ['download', '-l', 'en', '-p', 'podnapisi', video_name])

        assert result.exit_code == 0
        assert result.out.startswith('Collecting videos')
        assert result.out.endswith('Downloaded 1 subtitle\n')

        subtitle_filename = os.path.splitext(video_name)[0] + '.en.srt'
        # collect files recursively
        files = [os.fspath(p.relative_to(td)) for p in Path(td).rglob('*')]
        assert subtitle_filename in files

        content = open(subtitle_filename, encoding='utf-8-sig').read()

    expected = dedent(
        """\
        1
        00:00:02,090 --> 00:00:03,970
        Greetings.

        2
        00:00:04,080 --> 00:00:05,550
        Sgniteerg.

        """
    )
    assert content.startswith(expected)


def test_cli_download_directory(cli_runner: CliRunner) -> None:
    movie_name = os.path.join('Man of Steel (2013)', 'man.of.steel.2013.720p.bluray.x264-felony.mkv')
    episode_name = 'Marvels.Agents.of.S.H.I.E.L.D.S02E06.720p.HDTV.x264-KILLERS.mkv'

    with cli_runner.isolated_filesystem() as td:
        ensure(movie_name)
        ensure(episode_name)

        result = cli_runner.run(subliminal_cli, ['download', '-l', 'en', '-p', 'podnapisi', '.'])

        assert result.exit_code == 0
        assert result.out.startswith('Collecting videos')
        assert result.out.endswith('Downloaded 2 subtitles\n')

        subtitle_movie_filename = os.path.splitext(movie_name)[0] + '.en.srt'
        subtitle_episode_filename = os.path.splitext(episode_name)[0] + '.en.srt'

        # collect files recursively
        files = [os.fspath(p.relative_to(td)) for p in Path(td).rglob('*')]
        assert subtitle_movie_filename in files
        assert subtitle_episode_filename in files


@pytest.mark.parametrize('use_absolute_path', ['never', 'always', 'fallback'])
def test_cli_download_use_absolute_path(
    cli_runner: CliRunner,
    use_absolute_path: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: os.PathLike[str],
) -> None:
    video_folder = 'Doctor Who S01'
    video_name = '1x1.mkv'

    with cli_runner.isolated_filesystem() as td:
        folder_name = Path(td) / video_folder
        full_video_path = folder_name / video_name
        ensure(full_video_path)
        monkeypatch.chdir(folder_name)

        # Need --verbose for the message to appear
        result = cli_runner.run(
            subliminal_cli,
            ['download', '-l', 'en', '--use-absolute-path', use_absolute_path, '-v', '-p', 'podnapisi', video_name],
        )

        assert result.exit_code == 1  # nothing downloaded in any mode
        if use_absolute_path == 'never':
            assert 'Insufficient data to process the guess' in result.out
            assert '0 video collected / 0 video ignored / 1 error' in result.out

        elif use_absolute_path == 'fallback':
            assert 'Insufficient data to process the guess' in result.out
            assert '1 video collected / 0 video ignored / 0 error' in result.out

        elif use_absolute_path == 'always':
            assert 'Insufficient data to process the guess' not in result.out
            assert '1 video collected / 0 video ignored / 0 error' in result.out


@pytest.mark.parametrize(
    ('encoding', 'real_encoding'),
    [
        ('', 'windows-1251'),
        ('""', 'windows-1251'),
        ("''", 'windows-1251'),
        (None, 'utf-8'),
        ('utf-8', 'utf-8'),
    ],
)
def test_cli_download_encoding(cli_runner: CliRunner, encoding: str | None, real_encoding: str) -> None:
    video_name = 'Marvels.Agents.of.S.H.I.E.L.D.S02E06.720p.HDTV.x264-KILLERS.mkv'

    cli_args = ['download', '-l', 'ukr', '-p', 'podnapisi', video_name]
    if encoding is not None:
        cli_args.extend([f'--encoding={encoding}'])

    with cli_runner.isolated_filesystem() as td:
        result = cli_runner.run(subliminal_cli, cli_args)

        assert result.exit_code == 0
        subtitle_filename = os.path.splitext(video_name)[0] + '.uk.srt'
        # collect files recursively
        files = [os.fspath(p.relative_to(td)) for p in Path(td).rglob('*')]
        assert subtitle_filename in files

        content = open(subtitle_filename, encoding=real_encoding).read()

    expected = dedent(
        """\
        1
        00:00:02,090 --> 00:00:03,970
        Привіт!

        2
        00:00:04,080 --> 00:00:05,550
        Тівирп!

        """
    )
    assert content.startswith(expected)


def test_cli_download_subtitle_format(cli_runner: CliRunner) -> None:
    video_name = 'Marvels.Agents.of.S.H.I.E.L.D.S02E06.720p.HDTV.x264-KILLERS.mkv'

    with cli_runner.isolated_filesystem() as td:
        result = cli_runner.run(
            subliminal_cli,
            ['download', '-l', 'en', '-p', 'podnapisi', video_name, '--subtitle-format', 'ass'],
        )

        assert result.exit_code == 0
        subtitle_filename = os.path.splitext(video_name)[0] + '.en.ass'
        # collect files recursively
        files = [os.fspath(p.relative_to(td)) for p in Path(td).rglob('*')]
        assert subtitle_filename in files

        content = open(subtitle_filename).read()

    expected = dedent(
        """\
        [Events]
        Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
        Dialogue: 0,0:00:02.09,0:00:03.97,Default,,0,0,0,,Greetings.
        Dialogue: 0,0:00:04.08,0:00:05.55,Default,,0,0,0,,Sgniteerg.
        """
    )
    assert content.endswith(expected)


def test_cli_download_hearing_impaired(cli_runner: CliRunner) -> None:
    video_name = 'Marvels.Agents.of.S.H.I.E.L.D.S02E06.720p.HDTV.x264-KILLERS.mkv'

    cli_args = ['download', '-l', 'en', '--hearing-impaired', '--category-suffix', '-p', 'gestdown', video_name]
    with cli_runner.isolated_filesystem() as td:
        result = cli_runner.run(subliminal_cli, cli_args)

        assert result.exit_code == 0
        assert result.out.endswith('Downloaded 1 subtitle\n')

        subtitle_filename = os.path.splitext(video_name)[0] + '.[hi].en.srt'
        # collect files recursively
        files = [os.fspath(p.relative_to(td)) for p in Path(td).rglob('*')]
        assert subtitle_filename in files

        content = open(subtitle_filename, encoding='utf-8-sig').read()

    assert '[hearing impaired]' in content


def test_cli_download_foreign_only(cli_runner: CliRunner) -> None:
    video_name = 'Marvels.Agents.of.S.H.I.E.L.D.S02E06.720p.HDTV.x264-KILLERS.mkv'

    cli_args = ['download', '-l', 'en', '--foreign-only', '--category-suffix', '-p', 'gestdown', video_name]
    with cli_runner.isolated_filesystem() as td:
        result = cli_runner.run(subliminal_cli, cli_args)

        assert result.exit_code == 0
        assert result.out.endswith('Downloaded 1 subtitle\n')

        subtitle_filename = os.path.splitext(video_name)[0] + '.[fo].en.srt'
        assert subtitle_filename in os.listdir(td)

        content = open(subtitle_filename, encoding='utf-8-sig').read()

    assert '[foreign only]' in content


@pytest.mark.parametrize('video_exists', [False, True])
def test_cli_download_ignored_video(cli_runner: CliRunner, video_exists: bool) -> None:
    video_name = 'Marvels.Agents.of.S.H.I.E.L.D.S02E06.720p.HDTV.x264-KILLERS.mkv'

    with cli_runner.isolated_filesystem():
        # Create the video and a subtitle for this language
        if video_exists:
            ensure(video_name)
        ensure(Path(video_name).with_suffix('.en.srt'))
        result = cli_runner.run(subliminal_cli, ['download', '-vv', '-l', 'en', '-p', 'gestdown', video_name])

        assert result.exit_code == 0
        assert '1 video ignored' in result.out


@pytest.mark.parametrize('only_force_external', [False, True])
def test_cli_download_force_external_subtitles(cli_runner: CliRunner, only_force_external: bool) -> None:
    video_name = 'Marvels.Agents.of.S.H.I.E.L.D.S02E06.720p.HDTV.x264-KILLERS.mkv'

    with cli_runner.isolated_filesystem():
        # Create the video and a subtitle for this language
        ensure(video_name)
        ensure(Path(video_name).with_suffix('.en.srt'))

        cli_args = ['download', '-vv', '-l', 'en', '-p', 'gestdown', video_name]
        cli_args.append('--force-external-subtitles' if only_force_external else '--force')
        result = cli_runner.run(subliminal_cli, cli_args)

        assert result.exit_code == 0
        assert '1 subtitle downloaded' in result.out


def test_cli_download_with_config(cli_runner: CliRunner) -> None:
    video_name = 'Marvels.Agents.of.S.H.I.E.L.D.S02E06.720p.HDTV.x264-KILLERS.mkv'

    with cli_runner.isolated_filesystem() as td:
        with open('subliminal.toml', 'w') as f:
            content = dedent(
                """\
                [default]
                # a default option
                debug = false

                [download]
                # a mandatory option is defined in the config file
                language = ["en"]
                # an option is used
                provider = ["gestdown"]
                # that will be transformed in tuple
                hearing_impaired = false

                [provider.gestdown]
                # provider options are parsed
                timeout = 30

                """
            )
            f.write(content)

        result = cli_runner.run(subliminal_cli, ['--config', 'subliminal.toml', 'download', video_name])

        assert result.exit_code == 0
        assert result.out.startswith('Collecting videos')
        assert '1 subtitle' in result.out

        subtitle_filename = os.path.splitext(video_name)[0] + '.en.srt'
        # collect files recursively
        files = [os.fspath(p.relative_to(td)) for p in Path(td).rglob('*')]
        assert subtitle_filename in files


def test_cli_download_with_config_with_toml_error(cli_runner: CliRunner) -> None:
    video_name = 'Marvels.Agents.of.S.H.I.E.L.D.S02E06.720p.HDTV.x264-KILLERS.mkv'

    with cli_runner.isolated_filesystem():
        with open('subliminal.toml', 'w') as f:
            content = dedent(
                """\
                [default]
                # TOML value error: False -> false
                debug = False

                """
            )
            f.write(content)

        result = cli_runner.run(
            subliminal_cli,
            ['--debug', '--config', 'subliminal.toml', 'download', '-l', 'en', video_name],
        )

        assert result.exit_code == 0
        # TOML error in the config file means that the config file is not used
        assert 'Cannot read the configuration file' in result.err


def test_cli_download_with_config_with_option_error(cli_runner: CliRunner) -> None:
    video_name = 'Marvels.Agents.of.S.H.I.E.L.D.S02E06.720p.HDTV.x264-KILLERS.mkv'

    with cli_runner.isolated_filesystem():
        with open('subliminal.toml', 'w') as f:
            content = dedent(
                """\
                [default]
                debug = false

                [download]
                # type error: should be a list
                language = "en"

                """
            )
            f.write(content)

        result = cli_runner.run(
            subliminal_cli,
            ['--debug', '--config', 'subliminal.toml', 'download', video_name],
        )

        assert result.exit_code > 0
        # Error in the config file is treated as an error in the CLI arguments
        assert 'Value must be an iterable' in result.err


def test_cli_download_with_config_undefined_option_error(cli_runner: CliRunner) -> None:
    video_name = 'Marvels.Agents.of.S.H.I.E.L.D.S02E06.720p.HDTV.x264-KILLERS.mkv'

    with cli_runner.isolated_filesystem():
        with open('subliminal.toml', 'w') as f:
            content = dedent(
                """\
                [default]
                debug = false

                [download]
                language = ["en"]
                # BadParameter: not defined
                undefined_option = true

                """
            )
            f.write(content)

        result = cli_runner.run(
            subliminal_cli,
            ['--debug', '--config', 'subliminal.toml', 'download', video_name],
        )

        assert result.exit_code > 0
        # Error in the config file is treated as an error in the CLI arguments
        assert 'Invalid configuration file' in result.err


def test_cli_download_with_config_undefined_option_warning(cli_runner: CliRunner) -> None:
    video_name = 'Marvels.Agents.of.S.H.I.E.L.D.S02E06.720p.HDTV.x264-KILLERS.mkv'

    with cli_runner.isolated_filesystem():
        with open('subliminal.toml', 'w') as f:
            content = dedent(
                """\
                [default]
                debug = false

                [refiner.undefined_refiner]
                apikey = "not-a-password"

                [download]
                language = ["en"]
                foreign_only = false

                """
            )
            f.write(content)

        result = cli_runner.run(
            subliminal_cli,
            ['--debug', '--config', 'subliminal.toml', 'download', video_name],
        )

        assert result.exit_code == 0
        # Warning shown
        assert 'Warning: Unused entries in the configuration file' in result.err


def test_cli_download_with_generated_config(cli_runner: CliRunner) -> None:
    video_name = 'Marvels.Agents.of.S.H.I.E.L.D.S02E06.720p.HDTV.x264-KILLERS.mkv'

    with cli_runner.isolated_filesystem() as td:
        doc = generate_default_config(commented=False)
        with open('subliminal.toml', 'w') as f:
            f.write(doc)

        result = cli_runner.run(subliminal_cli, ['--config', 'subliminal.toml', 'download', '-l', 'en', video_name])

        assert result.exit_code == 0
        assert result.out.startswith('Collecting videos')
        assert '1 subtitle' in result.out

        subtitle_filename = os.path.splitext(video_name)[0] + '.en.srt'
        # collect files recursively
        files = [os.fspath(p.relative_to(td)) for p in Path(td).rglob('*')]
        assert subtitle_filename in files


def test_cli_download_name_sed(cli_runner: CliRunner, monkeypatch: pytest.MonkeyPatch) -> None:
    import subliminal.cli.commands.download_best as dl

    captured: list[tuple[str, str | None]] = []
    orig_scan_path = dl.scan_path

    def spy_scan_path(filepath: str, *, name: str | None = None) -> object:
        captured.append((os.path.basename(os.fspath(filepath)), name))
        return orig_scan_path(filepath, name=name)

    monkeypatch.setattr(dl, 'scan_path', spy_scan_path)

    with cli_runner.isolated_filesystem():
        result = cli_runner.run(
            subliminal_cli,
            [
                'download',
                '-l',
                'en',
                '-p',
                'podnapisi',
                '--name',
                r's/.*YP-1R-([0-9]+)x([0-9]+).*/My Little Pony S\1E\2.mkv/',
                'YP-1R-01x05-720p.mkv',
            ],
        )

        assert result.exit_code == 1  # no subtitle downloaded for this name
        assert ('YP-1R-01x05-720p.mkv', 'My Little Pony S01E05.mkv') in captured


def test_cli_download_name_static(cli_runner: CliRunner, monkeypatch: pytest.MonkeyPatch) -> None:
    import subliminal.cli.commands.download_best as dl

    captured: list[tuple[str, str | None]] = []
    orig_scan_path = dl.scan_path

    def spy_scan_path(filepath: str, *, name: str | None = None) -> object:
        captured.append((os.path.basename(os.fspath(filepath)), name))
        return orig_scan_path(filepath, name=name)

    monkeypatch.setattr(dl, 'scan_path', spy_scan_path)

    # a static name starting with 's' and containing non-alphanumeric characters,
    # to check it is not mistaken for a sed-like substitution
    static_name = 's.w.a.t.2017.s01e01.720p.hdtv.x264-killers.mkv'
    with cli_runner.isolated_filesystem():
        result = cli_runner.run(
            subliminal_cli,
            ['download', '-l', 'en', '-p', 'podnapisi', '--name', static_name, 'badly-named-video.mkv'],
        )

        assert result.exit_code == 1  # no subtitle downloaded for this name
        # the same static name is passed to every file
        assert ('badly-named-video.mkv', static_name) in captured


def test_cli_download_name_ampersand(cli_runner: CliRunner, monkeypatch: pytest.MonkeyPatch) -> None:
    import subliminal.cli.commands.download_best as dl

    captured: list[tuple[str, str | None]] = []
    orig_scan_path = dl.scan_path

    def spy_scan_path(filepath: str, *, name: str | None = None) -> object:
        captured.append((os.path.basename(os.fspath(filepath)), name))
        return orig_scan_path(filepath, name=name)

    monkeypatch.setattr(dl, 'scan_path', spy_scan_path)

    with cli_runner.isolated_filesystem():
        result = cli_runner.run(
            subliminal_cli,
            [
                'download',
                '-l',
                'en',
                '-p',
                'podnapisi',
                '--name',
                r's/.*_-_([0-9]+)_.*/Panty & Stocking S01E\1.mkv/',
                'Garterbelt_-_07_xyz.mkv',
            ],
        )

        assert result.exit_code == 1  # no subtitle downloaded for this name
        # the literal ampersand in the title is preserved
        assert ('Garterbelt_-_07_xyz.mkv', 'Panty & Stocking S01E07.mkv') in captured


def test_cli_download_name_no_match_falls_back(cli_runner: CliRunner, monkeypatch: pytest.MonkeyPatch) -> None:
    import subliminal.cli.commands.download_best as dl

    captured: list[tuple[str, str | None]] = []
    orig_scan_path = dl.scan_path

    def spy_scan_path(filepath: str, *, name: str | None = None) -> object:
        captured.append((os.path.basename(os.fspath(filepath)), name))
        return orig_scan_path(filepath, name=name)

    monkeypatch.setattr(dl, 'scan_path', spy_scan_path)

    video_name = 'Marvels.Agents.of.S.H.I.E.L.D.S02E06.720p.HDTV.x264-KILLERS.mkv'
    with cli_runner.isolated_filesystem():
        result = cli_runner.run(
            subliminal_cli,
            ['download', '-l', 'en', '-p', 'podnapisi', '--name', r's/NOPE-([0-9]+)/E\1/', video_name],
        )

        assert result.exit_code == 0
        # name could not be resolved, fall back to scanning the path as-is
        assert (video_name, video_name) in captured


def test_cli_download_name_invalid_expression(cli_runner: CliRunner) -> None:
    with cli_runner.isolated_filesystem():
        result = cli_runner.run(
            subliminal_cli,
            ['download', '-l', 'en', '-p', 'podnapisi', '--name', 's/(/x/', 'foo.mkv'],
        )

        assert result.exit_code == 2
        assert 'Invalid value for --name' in result.err


def test_cli_download_multiple_name(cli_runner: CliRunner, monkeypatch: pytest.MonkeyPatch) -> None:
    import subliminal.cli.commands.download_best as dl

    captured: list[tuple[str, str | None]] = []
    orig_scan_path = dl.scan_path

    def spy_scan_path(filepath: str, *, name: str | None = None) -> object:
        captured.append((os.path.basename(os.fspath(filepath)), name))
        return orig_scan_path(filepath, name=name)

    monkeypatch.setattr(dl, 'scan_path', spy_scan_path)

    sed_name_1 = r's/.*YP-1R-([0-9]+)x([0-9]+).*/My Little Pony S\1E\2.mkv/'
    sed_name_2 = r's/.*_-_([0-9]+)_.*/Panty & Stocking S01E\1.mkv/'
    with cli_runner.isolated_filesystem():
        result = cli_runner.run(
            subliminal_cli,
            [
                'download',
                '-l',
                'en',
                '-p',
                'podnapisi',
                '--name',
                sed_name_1,
                '--name',
                sed_name_2,
                'YP-1R-01x05-720p.mkv',
                'Garterbelt_-_07_xyz.mkv',
            ],
        )

        assert result.exit_code == 1  # no subtitle downloaded
        assert ('YP-1R-01x05-720p.mkv', 'My Little Pony S01E05.mkv') in captured
        assert ('Garterbelt_-_07_xyz.mkv', 'Panty & Stocking S01E07.mkv') in captured


def test_cli_download_multiple_name_invalid_mixedin(cli_runner: CliRunner, monkeypatch: pytest.MonkeyPatch) -> None:
    import subliminal.cli.commands.download_best as dl

    captured: list[tuple[str, str | None]] = []
    orig_scan_path = dl.scan_path

    def spy_scan_path(filepath: str, *, name: str | None = None) -> object:
        captured.append((os.path.basename(os.fspath(filepath)), name))
        return orig_scan_path(filepath, name=name)

    monkeypatch.setattr(dl, 'scan_path', spy_scan_path)

    sed_name = r's/.*YP-1R-([0-9]+)x([0-9]+).*/My Little Pony S\1E\2.mkv/'
    static_name = 's.w.a.t.2017.s01e01.720p.hdtv.x264-killers.mkv'
    with cli_runner.isolated_filesystem():
        result = cli_runner.run(
            subliminal_cli,
            [
                'download',
                '-l',
                'en',
                '-p',
                'podnapisi',
                '--name',
                sed_name,
                '--name',
                static_name,
                'YP-1R-01x05-720p.mkv',
                'Garterbelt_-_07_xyz.mkv',
            ],
        )

        assert result.exit_code == 2
        assert 'A static name was found mixed-in' in result.err
