import pytest
from typer.testing import CliRunner

from remote_dev_ctrl import __version__
from remote_dev_ctrl.cli import app


@pytest.mark.parametrize("argument", ["--version", "-V", "version"])
def test_cli_version(argument):
    result = CliRunner().invoke(app, [argument])
    assert result.exit_code == 0
    assert result.output == f"rdc {__version__}\n"
