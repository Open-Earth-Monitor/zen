# Settings

zen has options for the times it waits, the number of tries and some limits. On a slow line, or with very large files, you may want other values than the defaults. You set them in a TOML file of your own, with no change in the code.

An option never holds a token. Give the token as an argument of the call, as `Zenodo(token=...)`. A file that has a token, a password or a secret is refused.

## Make the file

pip asks nothing at the installation, so zen cannot make the file then. Run this command once after `pip install zen-rdm`:

```bash
python -m zen settings --create
```

It prints the path of the file. The file has every option as a comment, with what it does. To change an option, take away the `# ` at the start of its line and write the new value. The options that you do not write keep their defaults. The command never writes over a file that exists.

## See the values in use

```bash
python -m zen settings
```

It prints one line for each option, with its value and where the value comes from: the path of a file, or `default`.

## Where the file is

- The file that the variable `ZEN_CONFIG` names, when it is set. If that file does not exist, zen raises an error.
- Else `zen/config.toml` in the configuration folder of the user: `~/.config` on Linux and macOS (or `XDG_CONFIG_HOME`, when it is set), and `%APPDATA%\zen\config.toml` on Windows.

A `config.toml` in the current folder is not read, so a folder that you download changes nothing.

An application made with PyInstaller needs the file of the defaults: add `--collect-data zen`.

## In a script

To use another file in one script, call `zen.configure`. It reads the file at once, so a mistake shows there. It holds for the next requests of the script.

```python
import pathlib
import zen

pathlib.Path('project.toml').write_text('[upload]\nmax_tries = 30\n', encoding='utf-8')
zen.configure('project.toml')
print(zen.settings.get('upload.max_tries'))
zen.configure()  # the file of the user again
```

```text
30
```

## Which value wins

From the strongest to the weakest:

1. An argument of the call, such as `max_retries` or `limit`.
2. An attribute given to the client, such as `timeout`, `upload_timeout` or `read_tries`.
3. The file (`zen.configure(...)`, `ZEN_CONFIG` or the file of the user).
4. The default.

With no argument and no attribute, or with `None` in them, the option is used. To wait with no limit of time, give the client `timeout = (None, None)`.

The level of the log is different: zen gives it to the logger `zen` when it reads the file. At the first use, a level other than `INFO` that your script gave to the logger after `import zen` stays. `zen.configure(...)`, with or without a file, sets the level of the file that it reads.

## The options

The times are in seconds. A time may have a decimal part. The tries, the waits and the bytes are whole numbers.

| Option | Default | Unit | What it does |
|---|---|---|---|
| `requests.connect_timeout` | 60 | seconds, above 0 | How long zen waits for the connection to the service. |
| `requests.read_timeout` | 900 | seconds, above 0 | How long zen waits for the answer of the service. |
| `requests.send_timeout` | 600 | seconds, above 0 | How long zen waits to send each piece of a file, and for the connection of that request. |
| `requests.read_tries` | 5 | tries, 1 or more | How many times the client tries a read before it fails. The old API and the downloads from other addresses try once. |
| `requests.read_delay` | 1 | seconds, 0 or more | The wait before the second try of a read. It doubles at each new try. |
| `rate_limit.max_waits` | 5 | times, 0 or more | How many times zen waits when the service limits the requests. With 0 it never waits. |
| `rate_limit.max_wait` | 3700 | seconds, 0 or more | The longest wait that zen takes when the service limits the requests. If the service asks for a longer one, zen gives the error at once. |
| `rate_limit.default_wait` | 60 | seconds, above 0 | The wait when the service limits the requests and does not tell for how long. |
| `upload.max_tries` | 15 | tries, 1 or more | How many times zen tries to send a file before it fails. |
| `upload.min_delay` | 10 | seconds, 0 or more | The shortest wait between two tries to send a file. It is not above `upload.max_delay`. |
| `upload.max_delay` | 60 | seconds, 0 or more | The longest wait between two tries to send a file. |
| `upload.same_error_tries` | 3 | tries, 2 or more | A file sent to a draft stops with an error when this many tries in a row fail with the same error, each after about the same time. The old API does not use it. |
| `upload.same_error_seconds` | 10 | seconds, 0 or more | A try counts for the rule above only when it ran at least this long. |
| `files.chunk_size` | 1048576 | bytes, 1024 or more | The size of each piece of a file that zen reads, sends or downloads. |
| `files.temp_folder` | `".zen"` | path, not empty | The folder where zen keeps a file that it downloads to send or to compare. A relative path is in the current folder, and `~` is the home folder. |
| `dataset.record_limit` | 50000000000 | bytes, 1 or more | The most bytes that a record of a collection may have. Zenodo allows 50 GB. |
| `log.level` | `"INFO"` | `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL` | How much zen tells while it works. |

## An example for a slow line

A file that gives more time to each request, and more tries to an upload. The other options keep their defaults.

```toml
[requests]
connect_timeout = 120
read_timeout = 1800
send_timeout = 1800

[upload]
max_tries = 30
```

## A wrong file

When the file is wrong, zen raises an error that names the file, the option and what it expects. Nothing of a wrong file is used. A wrong file is found at the first use, or when `zen.configure` reads it, and `import zen` never fails because of it. The command `python -m zen settings` prints the error and gives no traceback.

The faults are: a file that is not TOML, a section or an option that does not exist (zen gives the nearest name), a value of a wrong type or out of its range, and a key with `token`, `password` or `secret` in its name.
