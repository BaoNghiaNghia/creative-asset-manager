"""Exact offline-verified V6.1 role-aware candidate; explicit operator pin only.

The previous bundle remains selected until CAM's protected deployment config
is deliberately changed after Muse installation verification. These hashes
describe archive bytes and source fixtures, not a live installed runtime.
"""
BUNDLE_SHA256="60a36e0ddd979928511bb49ba0f4db079ce7170cdf9f0cdcd2f48f1ef55494b5"
REGISTRY={
    "bundlePinEvidence":"CAM_VERIFIED_ZIP_MANIFEST_20261129_ROLE_AWARE",
    "bundleBytesVerifiedByCAM":True,
    "bundleReportedBytes":254991,
    "bundleManifestSha256":"c1bff4387673d5587119d662035e8647825a982de7defb972ce9abcb301245ff",
    "bundleRegistrySha256":"96e5a81b7539dbf88fb53afb5e8a7be66f02ec8d76a9cd9f6c60647faaaf29ac",
    "batchPlannerSha256":"56c02e7a3ba7237eea1fbbdeffba8fb48fa358afd300c0bd839d2caa37d01639",
    "packRunnerSha256":"9f5e6c006c2e5e054b646c34ca6029a20219be8b93de9f6a359c5325c9a5ced7",
    "nativeRunnerSha256":"4871b44da85b39f9f6514a5607e24fbf74830a914e0e975e669b701b69185158",
    "nativePromptTemplateSha256":"190f383164ecbb0b6c1dced733fa3d0ce33aaa6d31e61041951cce57c269cd57",
    "qaSha256":"22bd10f442bf061d401ef36901753cb2f9035e60466c44edef833eb2327683a4",
    "outboxSha256":"ab6aebcdfa6fc6cf57e94330a6680d8495d640c4ebee0806dcef13ef1030ceb9",
    "recoveryStateSha256":"57c5c815e0ab80b1a04307a50c6b9042af9288d35439319505f44f55ecf98da9",
    "wornRepairEvidenceSha256":"911cac49e2e96a24c43b10dc088aaf4eb0044ef6221ef0c25f3f12574ec077c8",
    "wornRepairModuleSha256":"53342aff390eb945ddae6462749aa29307a059f89d75849f2ec0b08e4a130570",
    "wornRepairBundleVerified":True,
    "repairSubsetSupported":True,
    "roleAwareQaProtocol":"CAM_V61_ROLE_AWARE_QA_V1",
}

def choose(configured_sha,legacy_sha,legacy_registry):
    if configured_sha==BUNDLE_SHA256:
        return BUNDLE_SHA256,{**legacy_registry,**REGISTRY}
    return legacy_sha,dict(legacy_registry)
