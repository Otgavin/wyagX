# WyagX

This project is inspired by the idea of “write yourself a Git”,
but extends the concept with Python tooling, a modern CLI, and optional AI features.

## Installation

```bash
git clone https://github.com/<your-org>/wyagX
cd wyagX
pip install -e .
```

## Command help:
```bash
wyagX --help
```

## Quick Example
```bash
wyagX init demo
cd demo

echo "hello" > hello.txt
wyagX add hello.txt
wyagX commit -m "add hello"

wyagX branch dev
wyagX checkout dev
```

## Optional: AI Supprot
WyagX can read [openai] configuration to generate commit message or diff summary:
- ~/.config/git/config
- ~/.gitconfig
- .gitconfig (repo root)
- .git/config.toml

Example:
```bash
[openai]
api_key = "sk-..."
model = "gpt-4o-mini"
```

## License
MIT License. See `LICENSE` for details. Based on wyag (MIT).
