# Commit history index — baseline 1c206567 (2026-12-20)

This is a searchable historical index retrieved from GitHub commit search for the repository, deduplicated by SHA and sorted by author timestamp as exposed by the connector (timestamps are not topological ordering). It includes 164 retrieved commits, including early legacy work and superseded proposals. The exact historical intent is the commit subject; where subjects specify a file, that file is the recorded change. Detailed purposes, effect and validation are grouped by feature/PR in [development status](development-status.md). The index is not a fresh validation of every diff, nor a claim that every archived commit is independently deployed. Use the linked commit to inspect exact changes. The earlier blocking startup design is explicitly superseded by beb8118f and PR #6. Current target is [architecture](architecture.md), not historical commit text.

| Commit | Purpose / recorded change (commit subject) |
|---|---|
| [0a80287c](https://github.com/Samuel-Ovadya/shares_manager/commit/0a80287cab7a63d56ab534fe0c933e2935bf0b64) | clear text pwd |
| [bb0fd750](https://github.com/Samuel-Ovadya/shares_manager/commit/bb0fd7505b45b1fce6ee3ffe385b4d6357d6f554) | with secret-tools encrypted creds |
| [1fce1b4e](https://github.com/Samuel-Ovadya/shares_manager/commit/1fce1b4e2453874a4cca334032b086454df41048) | fixed services name ,files rights |
| [82a7f915](https://github.com/Samuel-Ovadya/shares_manager/commit/82a7f91523ec88e8b28f70cd7203861ec1f53fff) | working m killer not working |
| [44de9962](https://github.com/Samuel-Ovadya/shares_manager/commit/44de9962f427aa5609034b5a72030f5c021080f2) | killer working m services not working |
| [8d3726ae](https://github.com/Samuel-Ovadya/shares_manager/commit/8d3726ae495e98bb7e3091bb8606345818c1ab0d) | full working |
| [dfbd7353](https://github.com/Samuel-Ovadya/shares_manager/commit/dfbd7353d147540e7643fcc6dd8937ccb0ff41af) | PVE version added |
| [9e21434e](https://github.com/Samuel-Ovadya/shares_manager/commit/9e21434ebd64fdc6f53ecbdb80328ca8e2eb7e84) | stam |
| [231c36a7](https://github.com/Samuel-Ovadya/shares_manager/commit/231c36a72ebd7578f95d4fe6d2127900ac81b8f6) | almost working |
| [4ebe4e67](https://github.com/Samuel-Ovadya/shares_manager/commit/4ebe4e67f2486295296483aadf7bc6df80ef88ab) | Harden v2 share overwrite safety and rollback |
| [d21a96a1](https://github.com/Samuel-Ovadya/shares_manager/commit/d21a96a15aea4312ce24e27f0a9d38e4e92bd70b) | Serialize attachment lifecycle and make VM detach retryable |
| [a968183f](https://github.com/Samuel-Ovadya/shares_manager/commit/a968183f4872a78b7d36de090483394f181e7bea) | Reject LXC guest-path conflicts against live configuration |
| [71f1d467](https://github.com/Samuel-Ovadya/shares_manager/commit/71f1d46707cb3efc08a6b7a09cc3cd6210789808) | Merge pull request #1 from Samuel-Ovadya/fix/v2-lifecycle-safety |
| [4e66da9d](https://github.com/Samuel-Ovadya/shares_manager/commit/4e66da9d021a11285bd526b1fb9193661d3840f4) | Harden share lifecycle and report observed guest and mount status |
| [d1f7612c](https://github.com/Samuel-Ovadya/shares_manager/commit/d1f7612c26d1af91dfea92f6638e7c7298a53794) | Add isolated regression tests for CLI status and lifecycle |
| [bbabe3d8](https://github.com/Samuel-Ovadya/shares_manager/commit/bbabe3d8275858a3c730f28031672803edd1c86b) | Document local status contract and pre-deployment validation |
| [173360f2](https://github.com/Samuel-Ovadya/shares_manager/commit/173360f2bff009a420d7ecb4fa7699304a283a37) | Fix live status probes and optimize local inventory reads |
| [5dec4e88](https://github.com/Samuel-Ovadya/shares_manager/commit/5dec4e88082ad86761b5ca241bd6f3d47e7c5701) | Isolate attachment lock lifetimes and preserve removal output |
| [815a0906](https://github.com/Samuel-Ovadya/shares_manager/commit/815a09067105eb3032c76d5f8951ff2766d37b0b) | Merge PR #2: Harden v2 Shares Manager CLI and live status inspection |
| [95ba8cd2](https://github.com/Samuel-Ovadya/shares_manager/commit/95ba8cd21c8606f8cc2da319040bb8652b804f99) | docs: document v2 architecture, CLI, operations and live validation |
| [1f339962](https://github.com/Samuel-Ovadya/shares_manager/commit/1f339962dab16d140bed973a98f6f18671b2b505) | Merge pull request #3 from Samuel-Ovadya/docs/project-documentation |
| [22ec383e](https://github.com/Samuel-Ovadya/shares_manager/commit/22ec383e1d313db7a9b268e0fe9ccb5f618d7fc6) | Cluster CLI: add explicit IDs, ownership checks and scoped locking |
| [d1afd1b9](https://github.com/Samuel-Ovadya/shares_manager/commit/d1afd1b9138f81aede87e23361cd6c56a9676943) | Cluster CLI: test cluster integration primitives |
| [ebc4a7a5](https://github.com/Samuel-Ovadya/shares_manager/commit/ebc4a7a52a6baa65ceb310d1bdbba9af50de69a6) | Cluster CLI: document docs/cluster-integration.md |
| [01b0dd3f](https://github.com/Samuel-Ovadya/shares_manager/commit/01b0dd3f153786851080d36c54870f37111f83ab) | Cluster CLI: document docs/cli.md |
| [fcdec553](https://github.com/Samuel-Ovadya/shares_manager/commit/fcdec5533cdb83cd43cc48643b2920ad041e621f) | Cluster CLI: document docs/status-contract.md |
| [318182a1](https://github.com/Samuel-Ovadya/shares_manager/commit/318182a17df834407671b68b08e4f0a2ea2b7ad3) | Cluster CLI: document docs/architecture.md |
| [2862f38f](https://github.com/Samuel-Ovadya/shares_manager/commit/2862f38fdc1486fdc584eaeb162047fe4a8f8459) | Cluster CLI: document v2/CLI-validation.md |
| [baaf235c](https://github.com/Samuel-Ovadya/shares_manager/commit/baaf235c9777ce8c24e02b94d880add299ab5e7d) | Cluster CLI: document README.md |
| [7bbb3c1e](https://github.com/Samuel-Ovadya/shares_manager/commit/7bbb3c1e2ed89c882415a979a516a5d9e028cef6) | Document successful standalone cluster CLI live validation |
| [dd10b6f6](https://github.com/Samuel-Ovadya/shares_manager/commit/dd10b6f6b898099425d68ade5c7e77df5561a4a9) | Document standalone support and future node readiness requirements |
| [e779d81b](https://github.com/Samuel-Ovadya/shares_manager/commit/e779d81b1c21dd44ca714a37c2e0005bb5b8e0f1) | Document standalone support and future node readiness requirements |
| [7d31a492](https://github.com/Samuel-Ovadya/shares_manager/commit/7d31a492bce8c11143fec1a56cd11d3e6280944a) | Merge cluster CLI foundation with standalone live validation |
| [92566de0](https://github.com/Samuel-Ovadya/shares_manager/commit/92566de0009db6e91dbbbc35851be720af90e9a8) | Global config: add v2/config_manager.py |
| [7192896c](https://github.com/Samuel-Ovadya/shares_manager/commit/7192896c0239571c13b50eb954f0bc20aa20daab) | Global config: add v2/test_config_manager.py |
| [e7f43c0e](https://github.com/Samuel-Ovadya/shares_manager/commit/e7f43c0e10e3b05131b176cd4954970ad90d7574) | Global config: add docs/global-config.md |
| [f8de5875](https://github.com/Samuel-Ovadya/shares_manager/commit/f8de58756f1e907f5a6422fe192cf261b7b140bf) | Document read-only global configuration foundation |
| [ef13321a](https://github.com/Samuel-Ovadya/shares_manager/commit/ef13321a6f1da7311304f707ababbb150f577729) | Document read-only global configuration foundation |
| [1a48f78c](https://github.com/Samuel-Ovadya/shares_manager/commit/1a48f78c578cbcc7d9b09fb7e5fcb5d1fa0ee727) | Add restricted standalone configuration publication |
| [e5129077](https://github.com/Samuel-Ovadya/shares_manager/commit/e51290774ea2d504cc5009238244ceab51713a05) | Cover standalone CAS writer and deployment safety |
| [c670dd81](https://github.com/Samuel-Ovadya/shares_manager/commit/c670dd81f21c61cc4ed04e4056ad86ab903c5e39) | Document standalone writer contract and validation |
| [23de9cb9](https://github.com/Samuel-Ovadya/shares_manager/commit/23de9cb9ea796c93e2e7cf828d269f08967247fd) | Describe standalone configuration writer |
| [39830f2d](https://github.com/Samuel-Ovadya/shares_manager/commit/39830f2d3aeaa9cb3356ddbe4eca81e64ed168fc) | Record standalone publication and cluster write boundary |
| [70d2d0f4](https://github.com/Samuel-Ovadya/shares_manager/commit/70d2d0f4d6c3dc85d4b1c38ddfad6780591c2817) | Define read-only watcher logic before implementation |
| [cb524c9f](https://github.com/Samuel-Ovadya/shares_manager/commit/cb524c9fd13c7a2b24b779c01c9fd61b8ffd5861) | Record live standalone publication and link watcher design |
| [dc6062a2](https://github.com/Samuel-Ovadya/shares_manager/commit/dc6062a2d172a9460289bd29bc50a3fba214a235) | Record live standalone publication and link watcher design |
| [70e36b60](https://github.com/Samuel-Ovadya/shares_manager/commit/70e36b60a1ef481fa7d4ae2798cdc380b8bbf937) | Record live standalone publication and link watcher design |
| [e0e5c8e4](https://github.com/Samuel-Ovadya/shares_manager/commit/e0e5c8e4d1aac5be1e463f79e5008244e8cab922) | Document operator-triggered per-node reconciliation |
| [8c3a5132](https://github.com/Samuel-Ovadya/shares_manager/commit/8c3a51324b59db1c0afdbb6ee9244a51d11b98de) | Document operator-triggered per-node reconciliation |
| [2cf8f717](https://github.com/Samuel-Ovadya/shares_manager/commit/2cf8f7174b66add3fb8d9141cd82becabec93d58) | Implement read-only one-shot watcher and drift comparison |
| [755d0ca3](https://github.com/Samuel-Ovadya/shares_manager/commit/755d0ca3941956e576bdf634c24a5b44a20c2d46) | Test watcher decision logic and bounded CLI observer |
| [c697821c](https://github.com/Samuel-Ovadya/shares_manager/commit/c697821c9f922771588ff4ab0ecd61a674a4820a) | Document watcher one-shot contract and remaining limits |
| [896e3619](https://github.com/Samuel-Ovadya/shares_manager/commit/896e3619d60f134a6d5b5c06321c8d1c48fd9a47) | List initial read-only watcher implementation |
| [32f722a4](https://github.com/Samuel-Ovadya/shares_manager/commit/32f722a45a4a2e0ac728acd5f56b53c7578f50c4) | Add periodic read-only node watcher and atomic runtime snapshot |
| [55a3930a](https://github.com/Samuel-Ovadya/shares_manager/commit/55a3930a229f768311c95fa9becb891e6b4c4779) | Test scheduling snapshot freshness and failure handling |
| [061d6440](https://github.com/Samuel-Ovadya/shares_manager/commit/061d64407386dcfe2f8bbc5a7c19a24caeb70391) | Add local read-only systemd watcher service |
| [4d7851f5](https://github.com/Samuel-Ovadya/shares_manager/commit/4d7851f55ac9d8daec5b1cb10d0c406bdec82fcb) | Record standalone watcher validation and periodic snapshot design |
| [dd6662b3](https://github.com/Samuel-Ovadya/shares_manager/commit/dd6662b3d3a561b602c9a4c894ccabbd45c64df8) | Record standalone watcher validation and periodic snapshot design |
| [95d24807](https://github.com/Samuel-Ovadya/shares_manager/commit/95d248077733fc2c3bbe4ab36aa28a78ed01a516) | Record standalone watcher validation and periodic snapshot design |
| [715f4462](https://github.com/Samuel-Ovadya/shares_manager/commit/715f4462e48b2c8562d38ddc5a57375592322c5e) | Design standalone-first per-node operation queue and reconcile preview |
| [4d970bb5](https://github.com/Samuel-Ovadya/shares_manager/commit/4d970bb532b2eab104f017dafb19ce910bc4e4ac) | Record initial periodic watcher validation and link operation queue design |
| [6f8d3c83](https://github.com/Samuel-Ovadya/shares_manager/commit/6f8d3c83bcf02c20787bc712c850872939ccfe5a) | Record initial periodic watcher validation and link operation queue design |
| [cec716f0](https://github.com/Samuel-Ovadya/shares_manager/commit/cec716f0fccdb17532e57389126c0b010c0f0c54) | Record initial periodic watcher validation and link operation queue design |
| [7eba5249](https://github.com/Samuel-Ovadya/shares_manager/commit/7eba5249673f4827af977c764ad755c3b339c0e9) | Add standalone preview request queue metadata and CAS cancellation |
| [3b25303b](https://github.com/Samuel-Ovadya/shares_manager/commit/3b25303bf15fbccbc718e9b6a254978865225491) | Test queue validation publication deduplication and state transitions |
| [799cdc92](https://github.com/Samuel-Ovadya/shares_manager/commit/799cdc92d8712033a4afb3395b43115a2ca7a9bb) | Document queue foundation and standalone periodic polling result |
| [6d4a2d6a](https://github.com/Samuel-Ovadya/shares_manager/commit/6d4a2d6ae86bd837812fc844b7823cf158e153bf) | Document queue foundation and standalone periodic polling result |
| [4f636955](https://github.com/Samuel-Ovadya/shares_manager/commit/4f636955c940f335f2863953ee81ce86e53d3478) | Document queue foundation and standalone periodic polling result |
| [6233c89a](https://github.com/Samuel-Ovadya/shares_manager/commit/6233c89abc1964e55673dc984824ed98d17cf262) | Add persisted preview claims and bounded result state |
| [038ea427](https://github.com/Samuel-Ovadya/shares_manager/commit/038ea427e1e5bb03a3ed765a9a551978ef92cd9e) | Implement standalone read-only reconciliation preview worker |
| [11b687ce](https://github.com/Samuel-Ovadya/shares_manager/commit/11b687cea331eaf3b990db0360b4cff90de9f085) | Test preview planning claim recovery and stale request rejection |
| [37191e11](https://github.com/Samuel-Ovadya/shares_manager/commit/37191e1108bee4999b1d4b0e987dde63fe954180) | Record live queue validation and document preview worker |
| [e3ef11c7](https://github.com/Samuel-Ovadya/shares_manager/commit/e3ef11c7e445f5bbe739432e879135a6dbc22444) | List read-only preview queue worker |
| [db78d890](https://github.com/Samuel-Ovadya/shares_manager/commit/db78d890e48b0bb97f70ed0001a6342ec8e868e9) | Bound retries for transient queue lock contention |
| [d47c6759](https://github.com/Samuel-Ovadya/shares_manager/commit/d47c675984ca55a4d609e2eb8f0797af571e1aab) | Test bounded queue lock retry and no body replay |
| [6b0005fd](https://github.com/Samuel-Ovadya/shares_manager/commit/6b0005fd58f205e62ccc7804b130ad53878a92d6) | Add standalone read-only queue worker systemd unit |
| [29116730](https://github.com/Samuel-Ovadya/shares_manager/commit/291167304749b9caa7c22fa8389eae3c24f5ca4e) | Design explicit approved reconciliation execution and safe initial action subset |
| [6c521b3c](https://github.com/Samuel-Ovadya/shares_manager/commit/6c521b3c0a9910faca9cd56d76757b743ee4472b) | Record live read-only preview validation and background worker contract |
| [2677b355](https://github.com/Samuel-Ovadya/shares_manager/commit/2677b355e4de755592b4c5b3be8441c8a3c6f863) | Link executor design and background worker |
| [10ec2d35](https://github.com/Samuel-Ovadya/shares_manager/commit/10ec2d359ef487e50f7875319f98f8e062fe8f82) | Add read-only startup policy preflight: v2/startup_guard.py |
| [5c8a0392](https://github.com/Samuel-Ovadya/shares_manager/commit/5c8a039298ffea6bdb825a31880082a7e8687971) | Add read-only startup policy preflight: v2/test_startup_guard.py |
| [6f99cb61](https://github.com/Samuel-Ovadya/shares_manager/commit/6f99cb619f66b3157148fe8d9ae0e246fcc911e0) | Add read-only startup policy preflight: docs/startup-policy-guard.md |
| [88a7e946](https://github.com/Samuel-Ovadya/shares_manager/commit/88a7e946cabd9bdf06df31c0c00bd0841d3bc8b7) | Serialize startup policy operations: v2/pve_share_manager.sh |
| [9d7ed383](https://github.com/Samuel-Ovadya/shares_manager/commit/9d7ed3832d9e111a9c17a85a3211c3b9e15b6764) | Serialize startup policy operations: v2/test_cli.py |
| [77e17d94](https://github.com/Samuel-Ovadya/shares_manager/commit/77e17d94c5fdce8e7653b706b52adce149dc7932) | Serialize startup policy operations: v2/CLI-validation.md |
| [850d77a2](https://github.com/Samuel-Ovadya/shares_manager/commit/850d77a2b31d31178a244f5972d753c4045ffd90) | Serialize startup policy operations: docs/startup-policy-guard.md |
| [94f3dbb2](https://github.com/Samuel-Ovadya/shares_manager/commit/94f3dbb295c63a18acdc2c932d4b2c93d2e0b1f8) | Implement approved startup reconciliation: v2/startup_apply.py |
| [e6c4dac2](https://github.com/Samuel-Ovadya/shares_manager/commit/e6c4dac242345441f2e1d1805caf2096d71e11d4) | Implement approved startup reconciliation: v2/test_startup_apply.py |
| [b38be333](https://github.com/Samuel-Ovadya/shares_manager/commit/b38be3333e1983a1cb77f072adb6d7b4d9ae402f) | Implement approved startup reconciliation: v2/operation_queue.py |
| [5e37254d](https://github.com/Samuel-Ovadya/shares_manager/commit/5e37254db50b029da288870cde145f2f916a8b9e) | Implement approved startup reconciliation: v2/queue_worker.py |
| [bdb1518f](https://github.com/Samuel-Ovadya/shares_manager/commit/bdb1518fa705bd4b8550cf7e6b3706c3fbd9f579) | Implement approved startup reconciliation: v2/systemd/pveshare-queue-worker.service |
| [3ce2c8dd](https://github.com/Samuel-Ovadya/shares_manager/commit/3ce2c8dde512032a82133269d12938e7b1807e4a) | Implement approved startup reconciliation: docs/startup-policy-guard.md |
| [f28eb26e](https://github.com/Samuel-Ovadya/shares_manager/commit/f28eb26e27053ac203ad4856efd44a0935b39248) | Implement approved startup reconciliation: docs/operation-queue.md |
| [9a367c7f](https://github.com/Samuel-Ovadya/shares_manager/commit/9a367c7fe56dd72c1e6690b01eb82be51e8c4d3c) | Implement approved startup reconciliation: docs/reconcile-executor.md |
| [f8c03f0c](https://github.com/Samuel-Ovadya/shares_manager/commit/f8c03f0c10b8ccfd6d128e88097589f17c460523) | Document live standalone startup reconciliation validation |
| [9040a9d3](https://github.com/Samuel-Ovadya/shares_manager/commit/9040a9d34f8b7ce15a5d493c8082a0d2513abb13) | Document live standalone startup reconciliation validation |
| [7b3c0186](https://github.com/Samuel-Ovadya/shares_manager/commit/7b3c0186d4b3d82fbc44da5a10ac72b63ac99546) | Add host-local credential provisioning evidence: v2/credential_guard.py |
| [6b273f90](https://github.com/Samuel-Ovadya/shares_manager/commit/6b273f9017ef07c5c8ab3e44d4d032bc400c2608) | Add host-local credential provisioning evidence: v2/test_credential_guard.py |
| [c7455728](https://github.com/Samuel-Ovadya/shares_manager/commit/c7455728a5b88575736cb245b164b77744894bc5) | Add host-local credential provisioning evidence: v2/watcher.py |
| [4b4e9167](https://github.com/Samuel-Ovadya/shares_manager/commit/4b4e91673a3d895859ff06ae754e2e5015d6f1a3) | Add host-local credential provisioning evidence: docs/credential-provisioning.md |
| [a6109a6d](https://github.com/Samuel-Ovadya/shares_manager/commit/a6109a6d846a2d6c3b9bd6a54911b07ff917023b) | Credential replacement and access-denied handling: v2/startup_apply.py |
| [9d2b516f](https://github.com/Samuel-Ovadya/shares_manager/commit/9d2b516fe74d316822ec5dbdd2eb45c92580eb52) | Credential replacement and access-denied handling: v2/pve_share_manager.sh |
| [04725769](https://github.com/Samuel-Ovadya/shares_manager/commit/047257690f78e9c2d630ce16aaa1600644c78828) | Credential replacement and access-denied handling: v2/credential_guard.py |
| [a688d141](https://github.com/Samuel-Ovadya/shares_manager/commit/a688d1415004d2d23be83bbc63ca1ce20736409c) | Credential replacement and access-denied handling: v2/test_cli.py |
| [9d2bdc09](https://github.com/Samuel-Ovadya/shares_manager/commit/9d2bdc09fc2daa908966937438087e61958da3d1) | Credential replacement and access-denied handling: v2/test_credential_guard.py |
| [3ea65bfc](https://github.com/Samuel-Ovadya/shares_manager/commit/3ea65bfcc1766137e73f425f24693727b73c0c8c) | Credential replacement and access-denied handling: docs/credential-provisioning.md |
| [a03f4a32](https://github.com/Samuel-Ovadya/shares_manager/commit/a03f4a32e959e17b4a1efd03c33cb10092b4aa81) | Add explicit guarded share actions: v2/share_apply.py |
| [218eb28a](https://github.com/Samuel-Ovadya/shares_manager/commit/218eb28a7e520a2ffc5c101edabcef4cb065dd4f) | Add explicit guarded share actions: v2/operation_queue.py |
| [6a7b8a95](https://github.com/Samuel-Ovadya/shares_manager/commit/6a7b8a953f2b4f149e5f93981ec834b306635bca) | Add explicit guarded share actions: v2/queue_worker.py |
| [b5914f95](https://github.com/Samuel-Ovadya/shares_manager/commit/b5914f952d203ed4bf6b338ab1b6103853704fe3) | Add explicit guarded share actions: v2/test_share_apply.py |
| [2cf3de21](https://github.com/Samuel-Ovadya/shares_manager/commit/2cf3de2114e745d8de7bb5f79c2f3f42f7ff064f) | Add explicit guarded share actions: docs/share-actions.md |
| [d3c01b4b](https://github.com/Samuel-Ovadya/shares_manager/commit/d3c01b4bb5da7b07900a03920696f44653c1a8dc) | Guard explicit share teardown and live validation: v2/share_teardown.py |
| [c867bab7](https://github.com/Samuel-Ovadya/shares_manager/commit/c867bab7da4df6b4d322ee3366da80092cfb39ca) | Guard explicit share teardown and live validation: v2/share_apply.py |
| [769e1b2d](https://github.com/Samuel-Ovadya/shares_manager/commit/769e1b2d358cbd712c20a5d8aa9f4c11818b52fb) | Guard explicit share teardown and live validation: v2/operation_queue.py |
| [139cfdb8](https://github.com/Samuel-Ovadya/shares_manager/commit/139cfdb860fc7d8240b151551c9d6c9c4cc5531c) | Guard explicit share teardown and live validation: v2/test_share_teardown.py |
| [2d98c613](https://github.com/Samuel-Ovadya/shares_manager/commit/2d98c613e0677b5266fcfb0e25e8ad14fa614019) | Guard explicit share teardown and live validation: v2/live-share-actions.sh |
| [52e7d765](https://github.com/Samuel-Ovadya/shares_manager/commit/52e7d7650aba4f1153d1b308d14f4a32e4a59057) | Guard explicit share teardown and live validation: docs/share-actions.md |
| [d8f06d66](https://github.com/Samuel-Ovadya/shares_manager/commit/d8f06d66d3452efc69983703fd51e674a4b1d1f9) | Define global desired attachments and owner dependency: v2/attachment_manager.py |
| [dacab52f](https://github.com/Samuel-Ovadya/shares_manager/commit/dacab52f4a213ef2f822184fa082e6b96334b360) | Define global desired attachments and owner dependency: v2/watcher.py |
| [2d283b70](https://github.com/Samuel-Ovadya/shares_manager/commit/2d283b701da75cddcae21660c35f8e9221bab62f) | Define global desired attachments and owner dependency: v2/share_teardown.py |
| [7d0cd81c](https://github.com/Samuel-Ovadya/shares_manager/commit/7d0cd81c238013aa95753300b5f4e208f89f40aa) | Define global desired attachments and owner dependency: v2/test_attachment_manager.py |
| [311739b4](https://github.com/Samuel-Ovadya/shares_manager/commit/311739b45f0a5e46269d7892ae090296ec6e6391) | Define global desired attachments and owner dependency: docs/global-attachments.md |
| [1c1da10a](https://github.com/Samuel-Ovadya/shares_manager/commit/1c1da10a733cdb9bcdd778f2e985e2202f784a92) | Queue explicit stopped-guest attachment lifecycle: v2/pve_share_manager.sh |
| [b5ac4086](https://github.com/Samuel-Ovadya/shares_manager/commit/b5ac4086c7188cbc2dea75ed173a4ba407eff40d) | Queue explicit stopped-guest attachment lifecycle: v2/startup_apply.py |
| [a993cd37](https://github.com/Samuel-Ovadya/shares_manager/commit/a993cd371cd7bb40d42d9092117c321218a5f9a2) | Queue explicit stopped-guest attachment lifecycle: v2/attachment_apply.py |
| [b9d49e0e](https://github.com/Samuel-Ovadya/shares_manager/commit/b9d49e0e0da927cfa2fb9f6bdf6cd0aba91b0c1e) | Queue explicit stopped-guest attachment lifecycle: v2/operation_queue.py |
| [d192736a](https://github.com/Samuel-Ovadya/shares_manager/commit/d192736a7cdc0b8ef6bbd326b43a02608809c876) | Queue explicit stopped-guest attachment lifecycle: v2/queue_worker.py |
| [c9f73ac8](https://github.com/Samuel-Ovadya/shares_manager/commit/c9f73ac8c187167aecadbb0624a9b60ef81caaf0) | Queue explicit stopped-guest attachment lifecycle: v2/test_cli.py |
| [4f7d5f4c](https://github.com/Samuel-Ovadya/shares_manager/commit/4f7d5f4cf6db3b95f266b988aa0fd79e83fe5125) | Queue explicit stopped-guest attachment lifecycle: v2/test_attachment_apply.py |
| [bf389970](https://github.com/Samuel-Ovadya/shares_manager/commit/bf3899705b6a4f8ab50a22f345effa8527732f3e) | Queue explicit stopped-guest attachment lifecycle: docs/global-attachments.md |
| [4ad933db](https://github.com/Samuel-Ovadya/shares_manager/commit/4ad933db70da26237b7dec83708564cf51d3d465) | Queue explicit stopped-guest attachment lifecycle: v2/live-attachment-actions.sh |
| [174b4ecf](https://github.com/Samuel-Ovadya/shares_manager/commit/174b4ecf56456b4811cca4d604279c3316de5ccb) | Attachment startup-only verification policy: v2/pve_share_manager.sh |
| [08a8ab81](https://github.com/Samuel-Ovadya/shares_manager/commit/08a8ab8198e1e0929586df2981bd7f48d3842929) | Attachment startup-only verification policy: v2/startup_apply.py |
| [2cd10d41](https://github.com/Samuel-Ovadya/shares_manager/commit/2cd10d41b48af0c461d52d24ef142bd96027d1da) | Attachment startup-only verification policy: v2/attachment_startup.py |
| [fc3ff582](https://github.com/Samuel-Ovadya/shares_manager/commit/fc3ff582829c1302a8069520d180818930ec6907) | Attachment startup-only verification policy: v2/attachment_apply.py |
| [7b81acd5](https://github.com/Samuel-Ovadya/shares_manager/commit/7b81acd597c403d62211cc698df14fb1940e42ab) | Attachment startup-only verification policy: v2/operation_queue.py |
| [2d99a5df](https://github.com/Samuel-Ovadya/shares_manager/commit/2d99a5dfa8162eb74490d3cf2dc147951aee905c) | Attachment startup-only verification policy: v2/test_cli.py |
| [66cd7e09](https://github.com/Samuel-Ovadya/shares_manager/commit/66cd7e099b346d95a1339a38738b552d2d0d7349) | Attachment startup-only verification policy: v2/test_attachment_startup.py |
| [eee62f53](https://github.com/Samuel-Ovadya/shares_manager/commit/eee62f53571179c4d359a106d1e7c7f8d500d654) | Attachment startup-only verification policy: docs/global-attachments.md |
| [441da564](https://github.com/Samuel-Ovadya/shares_manager/commit/441da564f32444943d4cc60f82720776cf1229bf) | Attachment startup-only verification policy: v2/live-attachment-startup.sh |
| [de1057a1](https://github.com/Samuel-Ovadya/shares_manager/commit/de1057a1e87b36760044e6f54c6aecc3be419d4c) | Merge validated standalone global configuration and attachment milestone |
| [52b4eef9](https://github.com/Samuel-Ovadya/shares_manager/commit/52b4eef967e1bf91dc6ca0f77d0ba036bab339b8) | Design standalone fail-closed guest pre-start protection |
| [beb8118f](https://github.com/Samuel-Ovadya/shares_manager/commit/beb8118ffca78b9bb466e68e679ffcb97ba7c7a4) | Correct design: advisory guest readiness only, never block guest startup |
| [48f1ae7c](https://github.com/Samuel-Ovadya/shares_manager/commit/48f1ae7c9a9d9b4d90e15be86812947acf2e63c4) | Align docs/cluster-integration.md with non-blocking guest lifecycle |
| [070c90ea](https://github.com/Samuel-Ovadya/shares_manager/commit/070c90eae5ab4727ebd2184114a444588a92e961) | Align docs/watcher-design.md with non-blocking guest lifecycle |
| [54b86143](https://github.com/Samuel-Ovadya/shares_manager/commit/54b86143ac60259b15575d8b74e1ca98dddf1b0e) | Align docs/architecture.md with non-blocking guest lifecycle |
| [c6c2f949](https://github.com/Samuel-Ovadya/shares_manager/commit/c6c2f9498f25bfd3c6a4e5156753a137c9460a5d) | Merge pull request #6 from Samuel-Ovadya/feature/guest-startup-guard |
| [b64878d5](https://github.com/Samuel-Ovadya/shares_manager/commit/b64878d511ae7072975067ea44bfe4735ed96130) | Add read-only cluster membership discovery: v2/watcher.py |
| [ef10d74a](https://github.com/Samuel-Ovadya/shares_manager/commit/ef10d74a0b0711c01401074f466d9a294e45ac00) | Add read-only cluster membership discovery: v2/test_watcher.py |
| [7e9ec620](https://github.com/Samuel-Ovadya/shares_manager/commit/7e9ec62031f2b8fba5275c5e6fd958051366c500) | Add read-only cluster membership discovery: v2/test_attachment_manager.py |
| [1c87e1e3](https://github.com/Samuel-Ovadya/shares_manager/commit/1c87e1e3633ef2ea487296e3ca332ff7fcbab892) | Document read-only cluster discovery contract and validation limits |
| [4188a26f](https://github.com/Samuel-Ovadya/shares_manager/commit/4188a26fe8df6ee29138b790f276125744fbb985) | Record standalone live validation of cluster discovery |
| [4d834724](https://github.com/Samuel-Ovadya/shares_manager/commit/4d834724e833a74f7c09f7b319b8da9510ab2ce1) | Merge pull request #7 from Samuel-Ovadya/feature/cluster-node-discovery |
| [a7b4483b](https://github.com/Samuel-Ovadya/shares_manager/commit/a7b4483b9d616d95bc53d3e1bafe241da1e3fb29) | Report advisory share dependency readiness: v2/watcher.py |
| [1f0d8fe3](https://github.com/Samuel-Ovadya/shares_manager/commit/1f0d8fe38bec92e8c6dde19edc12c5eebd20bba0) | Report advisory share dependency readiness: v2/test_watcher.py |
| [c3d4ba56](https://github.com/Samuel-Ovadya/shares_manager/commit/c3d4ba566f5ee04ee4cf8345229f6036899059f4) | Report advisory share dependency readiness: v2/test_attachment_manager.py |
| [b2cb5fa2](https://github.com/Samuel-Ovadya/shares_manager/commit/b2cb5fa24b9591ac009575ddc2a21865bc51bceb) | Document advisory dependency evidence and limitations |
| [da74b65e](https://github.com/Samuel-Ovadya/shares_manager/commit/da74b65eb636450992411990dbaddec33a4eb485) | Record standalone dependency readiness live validation |
| [9dbbee41](https://github.com/Samuel-Ovadya/shares_manager/commit/9dbbee410801987e8cb92a1c2663e9ba5c7786d3) | Merge pull request #8 from Samuel-Ovadya/feature/share-dependency-readiness |
| [787bfbbf](https://github.com/Samuel-Ovadya/shares_manager/commit/787bfbbfb879d8f14c340352f77517f4c844f108) | Add read-only status aggregation: v2/status_aggregator.py |
| [556b3581](https://github.com/Samuel-Ovadya/shares_manager/commit/556b358150cf2f663edad4d571e7f912ed66cc22) | Add read-only status aggregation: v2/test_status_aggregator.py |
| [600650e1](https://github.com/Samuel-Ovadya/shares_manager/commit/600650e16f06031478edad5c2ef81fd5bced5508) | Document aggregation contract and transport boundary |
| [232be706](https://github.com/Samuel-Ovadya/shares_manager/commit/232be706fb970fcce6f412c4ce104265659e894d) | Record standalone live aggregation validation |
| [1c206567](https://github.com/Samuel-Ovadya/shares_manager/commit/1c2065678334e358f62b1e66be9104dd4e0be3ea) | Merge pull request #9 from Samuel-Ovadya/feature/status-aggregation |

## Subsequent feature branch work

| Commit | Purpose / changes |
|---|---|
| [6fb100c](https://github.com/Samuel-Ovadya/shares_manager/commit/6fb100c9baecd7b9dd079ef223eec5b1d1ba76a8) | Documentation-only approved pull-based design and handoff |
| [3548a3a3](https://github.com/Samuel-Ovadya/shares_manager/commit/3548a3a316cb99de44ebdb4469c8c345865e1969) | Read-only node micro API; unprivileged HTTPS, client-auth TLS, fixed root Unix broker, systemd units, isolated tests; no existing runtime files modified. Pending live PVE test. |

| [6453feb](https://github.com/Samuel-Ovadya/shares_manager/commit/6453febb363491d05960cc4b6fdf36c8cabfcdd9) | API runtime and validation handoff documentation |
| [3008699](https://github.com/Samuel-Ovadya/shares_manager/commit/3008699c104590616850ade4e2e449894cda2fbf) | Pinned standalone live-validation pilot delivered with implementation |
| [96c7a03](https://github.com/Samuel-Ovadya/shares_manager/commit/96c7a03db34114e17eb48b7f52f3f09eefe2a1f9) | Isolate verified API observer from earlier installed watcher. Administrator-reported standalone live pilot passed 2026-12-21. |

| [e33b181](https://github.com/Samuel-Ovadya/shares_manager/commit/e33b18128365c0cc44282a9e0354c2eb16b0e016) | Record successful standalone API live pilot |
| [df94b3ae](https://github.com/Samuel-Ovadya/shares_manager/commit/df94b3ae1d7793be81de1aa7c2dadc97f22879ea) | Merge PR #10: authenticated on-demand read-only node API |
