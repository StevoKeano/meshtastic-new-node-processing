@echo off
cd /d "%~dp0"
pip uninstall -y K3ANO-NewNodes
python setup.py bdist_wheel
pip install -e .