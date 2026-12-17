# Security

Do not post production databases, real printer names, credentials, shift reports or other sensitive information in issues. Report only sanitized reproduction details. Until a dedicated reporting channel exists, ask the maintainer privately for an appropriate disclosure method before sending any sensitive technical detail.

This library does not perform authentication, authorization, network transport, or encryption. Applications must implement role checks and securely store their local databases. Never automatically retry an ambiguous print submission or run recovery while another worker is active.
