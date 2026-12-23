# Notes for agents and contributors

## Tests

```sh
.venv/bin/python -m pytest          # without python-gammu; two modules skip
docker build --target test .        # the whole suite, against libGammu
```

Run both before a commit. The second one is the real check: the worker thread
is only tested there, against gammu's dummy phone. Its connection string is
`none`, not `dummy`.

A new test must fail without the change it covers. Check that once.

## Code

- One thread owns the gammu connection. Nothing else may call gammu, and
  nothing slow may run on that thread.
- The API addresses groups, never phone numbers. Keep it so.
- A request is answered 200 only after the modem accepted the message.
- Do not add a parameter, option or hook before something uses it.
- The Python version, libGammu and python-gammu are pinned in the Dockerfile;
  the other dependencies in `requirements.txt`. Each version is written once.

## Text

This applies to the README, comments, docstrings and commit messages.

- Simple English and short sentences. Do not explain the obvious.
- Describe the general case. The Huawei E352b and a home lab are examples, not
  the only use.
- Say "non-ASCII text", not a particular alphabet, unless the alphabet matters.
- Use the em dash (—), not a double hyphen.
- Example phone numbers use country code +999, which is never assigned. Example
  hosts use the `.example` domain.
- No references to private plans, hosts or other repositories.

## Commits and branches

- Do not commit to `main`. Branch from it and open a pull request.
- One topic per pull request. CI must pass before the merge.
- A pull request is squashed into one commit on `main`. Its title becomes the
  subject: a short imperative sentence with a capital letter and no period,
  like "Drop PIN support". Its description becomes the body and says why.
