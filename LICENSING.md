# Mobile Slicer Core licensing

Mobile Slicer Core is an independent project. It is not affiliated with OrcaSlicer or Bambu Lab.

The default license for project-owned engine integrations, the slicing service, desktop helpers, and build tools is [GNU AGPL version 3 only](LICENSE). Redistribution must preserve all applicable notices. The MIT grant on the original printer TLS adapter is preserved in [resources/native/LICENSE](resources/native/LICENSE). The mobile client is developed in [Mobile-Slicer](https://github.com/SvenCarstensen/Mobile-Slicer).

OrcaSlicer and Bambu Studio, their artwork and generated catalogs, and other third-party software retain their original terms. See [component notices](resources/assets/licenses/) and the source revisions in [.gitmodules](.gitmodules) and [the catalog manifest](resources/assets/profiles/sources.json). These grants do not grant rights to product names or trademarks.

When distributing a combined Android build, supply the matching Core and client revisions, including the build recipes and notices. A local or remote mode toggle has no effect on a distributed binary's contents. Offer the exact corresponding source of a modified network service to all remote users free of charge, including via the public `/v1/source` route. Keep the source offer, build files and dependency information in sync with the deployed image or helper. Check all dependency licenses before publishing binaries.
