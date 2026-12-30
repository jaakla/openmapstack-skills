# Clean secret-scan fixture

Inert files that must pass `scripts/security/secrets.py`. They show the
accepted ways to name a credential without holding one: an environment
reference, an empty example variable and a placeholder such as `<your-token>`.
Hosts are under `example.invalid`. Nothing here is executed.
