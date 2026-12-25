# Linux release packages

Source builds work without a signing key. They can check the public release list and open the release page. A packaged build can also install signed updates after explicit approval. No production key or release is bundled in this checkout.

## Building a package

1. Match the release version in `VERSION`, `about.blood` and the release check in `worker`. Build and test on the target Linux architecture.
2. Run `./desktop/package-release "$output"` in a clean build tree. It invokes the installer in a temporary prefix and includes only the installed runtime. The output is `bloodmail-linux-aarch64.tar.gz` or `bloodmail-linux-x86_64.tar.gz`.
3. Sign the archive using the release signer in a separate signing environment. The detached signature uses OpenSSL `dgst -sha256` with an EC P-256 key. For an archive named `$package`, the signature file is `$package.sig`. Keep signing credentials out of the application, source tree and archive.
4. A stable release requires the archive and detached signature for each target under the matching GitHub release tag. Packaging and testing do not publish anything.

## Trust and activation

The installer accepts `BLOODMAIL_UPDATE_KEY` pointing to an independently authenticated PEM public key. The public key is pinned on installation. The downloaded package cannot replace it. A key change requires a new trusted installation.

Accounts → About can check for releases. Launch checks are opt-in. The download button on a keyed install names the version and asks to install on quit. When the download is verified, you can restart immediately or quit later. An interrupted session or open draft window defers activation until the next eligible launch. The updater checks the signature before unpacking, rejects unsafe paths and nonregular members, checks version and architecture, and verifies the signature again before activation. Installation requires write access to the application directory and its parent. The launcher waits until the prior app and its detached draft window have closed. Linux exchanges the runtime directories atomically. If validation fails the existing runtime remains in use. Themes, defaults, the desktop entry and user mail stay outside the exchanged tree.

## Offline tests

`./desktop/test-update` uses a temporary prefix, a locally generated disposable key, simulated HTTP responses and a test executable. It checks consent, tampering, platform mismatches, unsafe paths, replay, explicit restart, normal and abnormal exit, and activation with the draft window locked.
