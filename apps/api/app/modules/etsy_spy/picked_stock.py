"""Read-only pixel validation of a pinned supplier photo and the CAM master."""
import base64
import hashlib
import io
import math
import re

from PIL import Image
from fastapi import HTTPException

from . import picked_neck as neck

VERSION = "C1717_STOCK_INK_1"
FIT_VERSION = "C1717_STOCK_INK_2"
TOP_FIT_VERSION = "C1717_STOCK_INK_3"
COLLAR_CLEAR_VERSION = "C1717_STOCK_INK_4"
AUTO_FRAME_VERSION = "C1717_STOCK_INK_5"
AUTO_FRAME_V2_VERSION = "C1717_STOCK_INK_6"
AUTO_FRAME_V2_1_VERSION = "C1717_STOCK_INK_7"
MULTI_STOCK_VERSION = "GILDAN_STOCK_INK_1"
MULTI_STOCK_V2_VERSION = "GILDAN_STOCK_INK_2"
MULTI_STOCK_V2_1_VERSION = "GILDAN_STOCK_INK_3"
MULTI_STOCK_V2_2_VERSION = "GILDAN_STOCK_INK_4"
MULTI_STOCK_V2_3_VERSION = "GILDAN_STOCK_INK_5"
MULTI_STOCK_V2_4_VERSION = "GILDAN_STOCK_INK_6"
MULTI_STOCK_V2_5_VERSION = "GILDAN_STOCK_INK_7"
V2_LEGACY_STOCK_RENDERERS = (AUTO_FRAME_V2_VERSION, MULTI_STOCK_V2_VERSION)
V2_1_STOCK_RENDERERS = (
    AUTO_FRAME_V2_1_VERSION,
    MULTI_STOCK_V2_1_VERSION,
    MULTI_STOCK_V2_2_VERSION,
    MULTI_STOCK_V2_3_VERSION,
    MULTI_STOCK_V2_4_VERSION,
    MULTI_STOCK_V2_5_VERSION,
)
V2_STOCK_RENDERERS = (*V2_LEGACY_STOCK_RENDERERS, *V2_1_STOCK_RENDERERS)
C1717_FITTED_RENDERERS = (
    FIT_VERSION,
    TOP_FIT_VERSION,
    COLLAR_CLEAR_VERSION,
    AUTO_FRAME_VERSION,
    AUTO_FRAME_V2_VERSION,
    AUTO_FRAME_V2_1_VERSION,
)
FITTED_RENDERERS = (
    *C1717_FITTED_RENDERERS,
    MULTI_STOCK_VERSION,
    MULTI_STOCK_V2_VERSION,
    MULTI_STOCK_V2_1_VERSION,
    MULTI_STOCK_V2_2_VERSION,
    MULTI_STOCK_V2_3_VERSION,
    MULTI_STOCK_V2_4_VERSION,
    MULTI_STOCK_V2_5_VERSION,
)
C1717_RENDERERS = (VERSION, *C1717_FITTED_RENDERERS)
RENDERERS = (VERSION, *FITTED_RENDERERS)
REQUIRED = "creative-assets-prod"
PINS = {
    "Moss": "0f77af113ae0baaa2d82841e85a61238e27183cd8e7e3a0582c03b8658ef3a00",
    "Blue Jean": "7aa01ba7abbb21bab3419048c44af1cb786e9b426fd9a098055cf2af9a26cb66",
    "Brick": "6116b7053baad97b7ad94015f607ccf5298a39f9db15617307dccd63d13d094f",
    "Bay": "16145ea841d3dc67b0aa45d3e608b31182ab25b9ba2f507b9bb118587a9163c6",
    "Pepper": "c0c6ac169acb1953a6063770fd5c05df6300ede0ceec44ff774132ecdab7619b",
    "Grey": "6d692af185f7a599072941ef4aeb2639f4e16639027ce7ae188c394d00ffe481",
    "Ivory": "12ac55515deb84b1e25fd3d1716cbf0c9c3cacb0205c1e6e6d414484dd8b3f8d",
    "Sandstone": "7991355a0b6e91816160698a4f6fb1815bafd1d22289b7892f0411b07f33a3e6",
    "Black": "dbc6f563bac8e7cb6e5c53fa75d62498c4ae919629dc490ea47f0a6b6c3421c3",
    "White": "bf360489ebe6fd4eef5f26d810cba24a50588db2259f9a670b5e6828f8b46a3d",
    "Sage": "9815f1273ba98fea121a95ada60536eb41756bbbec752ac535da46e3e6ebb5e1",
    "Denim": "156f992480a8830e6a26cbebb4a674ed35ed429940fe3f3543e1147bf4edcecd",
    "Navy": "66c122f05e140fdbc8a1c0ba16c2dde5deecc26a036dbbe3a64093c58ec88176",
    "True Navy": "73d0a04d8e8b9a26c47d4e43d297456673fe319af1d62593226a15edbdd8df5e",
    "Blue Spruce": "fd3893488266c8ef62219a63173de67436a48a65f9cfa1042fcd0e1eaf9b7b3d",
    "Light Green": "1ee605d7bc2e6742f47508557498cb9c9df58f9f2f7a7e03cf025131189c2a13",
    "Espresso": "d82abb85d76a6f8fee3cfc565fc4ac20053d30174a1c8760ceef6b80224f1ded",
    "Ice Blue": "8206542445a542d80a6f8aef4cfd40e79e0b016e1a97e208f6c4c05dceac87e9",
    "Berry": "87b701f0ebc99666830efb6100a467e2c50631761c1a16ed4c15bec4d9f60a0c",
    "Red": "ad82b33cff41d7a63956929260337d7753dcb97a9236d647435f6f68e57e7b5d",
    "Seafoam": "2560f91a45ee84b721b3ec04733ea8bcff38fe4cda63ba7f7e4d76ce2c20ac6f",
    "Butter": "a771be8bfb8b1f1b681490e732af58c5096cdf7dd18d4c3ebd011664bc9543f1",
    "Chambray": "8b757a019128604727cd107fefac6215bc858454f879646593a261970ab50387",
    "Khaki": "d09670e9a84ee279553ffe1fbb338925a75c53f7f2c3a13743527b1f63688cc2",
    "Granite": "952289ffe9e1432349834e450006cfff6ecad00ed67ca238b0be59efd5b0f171",
    "Violet": "f2770c655b3c6510efa8dd07cfb78a67de0924d15db981b4771a6226e07a1cd4",
    "Blossom": "bcd341e9d75191d78fcc31d3886dde27c64fa55f3d475739dbe7d6955ac114b9",
    "Chalky Mint": "900b7be3a4e54da3864cb46336e91267a73728f7954548677010fdcc442979c5",
    "Crimson": "4513bcc227be0367ca337cfc191651210b0aae2e9510ffcbab6fc2c130848b1b",
    "Orchid": "06c2255448f6f01018006137fe18a74c3495bdae8a8c6089f50cc480f1cf84ad",
    "Watermelon": "3b981cff3a8b7caf180a3c2b06dd0d3c21c2a4eb3bf4aac70017fe3af2e0965d",
    "Terracotta": "8bdea2e87dc7db37f512fa970f10373f0d45f2ea2fa3c7719f184556c4aca4ae",
    "Mustard": "21eb1338f97d655d752395223ee372762164af998782d1d564d63b9f68ca16b9",
    "Flo Blue": "614cb4e3889ec2cf9bce4ae7409728d4af1be9a0b6d6389bc3013959781e59aa",
    "Sapphire": "b3aba1e77a44602a979f91a7368d6b093da7a5fa1c11e6e1a4a4b913676358fc",
}
G500_PINS = {
    "Black": "3e8a5d225e54f1caf550e1cc37f152fbced620932eb6572d4aec67ab3dc21086",
    "White": "62c0742e26afa0c2ab3ee60827d9ded1596d3491fbff342a23216be92688f349",
    "Navy": "476f3665fe9d74340935434d6110519977dc355737f12a6531cc3c5f950f8ac8",
    "Sport Gray": "8715ae301df74a63fe454459369b64fd5d70e016c56873af7ce7a51793a26c51",
    "Sand": "f0f04a846628fc9c436d423eeb71c4d4e7efc0024649b2f20aeaaaa1168c8703",
    "Light Blue": "cda93c424fab71a7462df51e983a7467582609cf039e158901d856007b0c0a42",
    "Light Pink": "2011c5013ab7e54421228be37070b579b6a262d5a274fa4b598a379d271cc6d0",
    "Royal": "6e81316009a73d5cf081c1a44e3dfda667f2925636b3f86d4363a27656bad4cb",
    "Ash": "4f62e81bde36decfb37e37f04b3d84f957bec91eb29615b4b21869059c1a55f5",
    "Indigo Blue": "e26eb733cd0f39d0f84f4ef3bdb5861ff033fb3ee7105784f22eb34c30626a70",
    "Irish Green": "0aead5f3465299653df363a81e6fc793f27b56fdde0bb81a936d885631db97f0",
    "Heliconia": "a55d07ccdc5ffd54b6592bd99516a2e0628a4eef2877bde0fb1742e3a6ce1c07",
    "Military Green": "f5bfb16fb6d248ea57f3399334fa53516c63cd878111f3512a01b45996591e86",
    "Maroon": "84ef27a3fcac375d9362f63bc0a36441eb13d2c14eb5668d27e9e1f2e1803b62",
    "Heather red": "2d59e2aea391255d449d4ba7234305ccec7a4a68aaa122a7f91890a200f661f4",
    "Dark Chocolate": "6feccf783ed0b2238339046ec510f5b46cdecc4ca2e0c0bde70ec780745f5bea",
    "Red": "bd07750bde1ad63ea22423da0682f172a7a74be5d75ed9ee824ffcf1b5f6df6e",
    "Forest Green": "f29d08939f8c5a44a8ea6420c1c91c43d93f1836055d2ca8014cef93e8d77ba8",
    "Graphite Heather": "48c8b74e899673aa451ba1951260b5deb487ba7f09940e8fb49995ede7f6c061",
    "Purple": "adad054a6ef8295176b6f70fd791b454f1df9eb77221ea8d3c50f222465def79",
}
G180_LEGACY_PINS = {
    "Black": "f22e0e8d23090d86022de95b2fdfc45fa0caff59c79f127daecb6b6bec080842",
    "White": "3cb858da44bfbfd3f9f79c3b37a79525f95f19e9cf0fd81e9d807d8f2ca605e7",
    "Navy": "919852fa12e82e6a18499b3dd5dee8f7097781814d401b60ce1f7558f6edcaf8",
    "Sport Gray": "d79a2e88fc195bccec38da381796d54e9da915a3dc4770880c5e0d81d73d293a",
    "Dark Heather": "1cce8fc6ef7fc525133272d32959aa7044752748a55f42afcde6eb951c13ad05",
    "Sand": "3b31f29432b103ffd078e6277e05c44aa45d177590191fbd8a77964cae210e24",
    "Light Pink": "b91c02634d22d613ac44d9b94a2275d45ac10e1e8bbbbe0cbf6fb44717b6b44d",
    "Ash": "b0194daabe5b2f0fb760408db327bc9a9223cd2477d37a47e4608d6daf271fc1",
    "Forest Green": "9917eed2bdd593d7de2bd019e071fbc68dbacfbea162da1dec1ec01011d4697f",
    "Maroon": "0469a80a688f9c6d55c07f6b98fe4e68683be2e373a9d0eb0133707cd5f08be7",
    "Royal": "b225f1935fb0c075d38b5c8f7d8b8a896a0e647f0b5e26b394aa9d26f69c864a",
    "Light Blue": "5a8ce7a2c72949ee968c870a862572126dd78bc4d775f9c9050971a3f39ae27b",
    "Heather Dark Green": "0b1559d556726fb326c6d3d0915eb09140cbb443a71e9d2f5ec35829eb991f95",
    "Heather Scarlet Red": "c59a27ebb671cc2d6c50527d3e41acaaf13bbdda9fe36d8c70fce1c5bfeb2be2",
    "Dark Chocolate": "64fba31c73ebb373367141bde5f4c9fd3767958699405d885b74ac69b56919e7",
    "Military Green": "63a12cc5e71d0ce21dbf9238879174bd8a55fc6665a2c4340be6fcd1dfecf36c",
    "Red": "50fde89ee30b38e4f0515fdf7749d41b9e01991f65539a582f83ba47a98469c0",
    "Heather Dark Navy": "d75cc87cb93edb4d5c0f452d4f430e8d21054462d88db40389466b415ecbbc38",
}
G180_PRESERVED_GILDAN_SHADES = frozenset({"Heather Scarlet Red", "Heather Dark Navy"})
G180_V5_PINS = {
    "Black": "275ace73e44067b1e3514e64bc37f69f60336c677ed32a4875c8e59f70e0a063",
    "White": "adf4c4fd56def2bdbd1e7abb12e8d98e1685ef55fd863b4be2e6def23f45038f",
    "Navy": "6e7801fb7b2277ac01e7ad3e967d9bd06fe2aa686ff4fdc6300e6cdf0a290a03",
    "Sport Gray": "e3014ad40584fd9f32ff3fb9a9888e29cca676da91568b92feef7b93d35e0b47",
    "Dark Heather": "1cf70c4948d977b1d1f491d83709ef1c2d512e418ffe3a529b4e099784f61073",
    "Sand": "6763cc759726474bfd7515ee7291a8683ce77959cfb4f00129fd872fb70e6df4",
    "Light Pink": "c2ceacf8fa953079d14e678630a6e6de909db969d9bc2a547cd0d1b71ea20b14",
    "Ash": "7683cecbbc01020f9d965525e774425c5ae76ef6a508d5cc78cce8660688d4e9",
    "Forest Green": "052420574eebfc903a9be7200f85fd7974d49a132351bc7e65e29705d22d4715",
    "Maroon": "35993c73d757fb957bc9659565a597a364b0704d67730eed7701852a9091d714",
    "Royal": "2f72fe1f8136fd6ddbd398eecb905652931291d5bf94e2baee05b48b11ab7080",
    "Light Blue": "ed1fda4701de247540fdced6c3e55563c0d1b11b6e77abd7b6a9d5199421b7b1",
    "Heather Dark Green": "2865772f3f59c0a1e0cb6dfcc8867957fabb767d8b1daea5ba2d82672f1086e4",
    "Dark Chocolate": "480f95a1757e6f761ff91ae21f257ec08606726ae45419e3b54650260be6bda5",
    "Military Green": "2a368164e5b4c6b2de4b149f035c8615957bdf23c951377751796d9c82cd13d9",
    "Red": "44e84256f118c3cf700ebba83c006c00cef885d98cfaed9420b820fcc1eeacd5",
}
G180_PINS = {
    "Black": "275ace73e44067b1e3514e64bc37f69f60336c677ed32a4875c8e59f70e0a063",
    "White": "adf4c4fd56def2bdbd1e7abb12e8d98e1685ef55fd863b4be2e6def23f45038f",
    "Navy": "6e7801fb7b2277ac01e7ad3e967d9bd06fe2aa686ff4fdc6300e6cdf0a290a03",
    "Sport Gray": "e3014ad40584fd9f32ff3fb9a9888e29cca676da91568b92feef7b93d35e0b47",
    "Dark Heather": "1cf70c4948d977b1d1f491d83709ef1c2d512e418ffe3a529b4e099784f61073",
    "Sand": "6763cc759726474bfd7515ee7291a8683ce77959cfb4f00129fd872fb70e6df4",
    "Light Pink": "c2ceacf8fa953079d14e678630a6e6de909db969d9bc2a547cd0d1b71ea20b14",
    "Ash": "7683cecbbc01020f9d965525e774425c5ae76ef6a508d5cc78cce8660688d4e9",
    "Forest Green": "052420574eebfc903a9be7200f85fd7974d49a132351bc7e65e29705d22d4715",
    "Maroon": "35993c73d757fb957bc9659565a597a364b0704d67730eed7701852a9091d714",
    "Royal": "2f72fe1f8136fd6ddbd398eecb905652931291d5bf94e2baee05b48b11ab7080",
    "Light Blue": "ed1fda4701de247540fdced6c3e55563c0d1b11b6e77abd7b6a9d5199421b7b1",
    "Heather Dark Green": "2865772f3f59c0a1e0cb6dfcc8867957fabb767d8b1daea5ba2d82672f1086e4",
    "Heather Scarlet Red": "c59a27ebb671cc2d6c50527d3e41acaaf13bbdda9fe36d8c70fce1c5bfeb2be2",
    "Dark Chocolate": "480f95a1757e6f761ff91ae21f257ec08606726ae45419e3b54650260be6bda5",
    "Military Green": "2a368164e5b4c6b2de4b149f035c8615957bdf23c951377751796d9c82cd13d9",
    "Red": "44e84256f118c3cf700ebba83c006c00cef885d98cfaed9420b820fcc1eeacd5",
    "Heather Dark Navy": "d75cc87cb93edb4d5c0f452d4f430e8d21054462d88db40389466b415ecbbc38",
}
G185_PINS = {
    "Black": "eb25c1a1ae1de4c670d482ed4f83661488172c7f123d8e71402c774b5fc4adb8",
    "White": "0443583144c6c5395b7c032d7b47a9ee0c95e681e873330b2d55cdd0c9279cea",
    "Navy": "d857641ca9d6dee5978f2b80e82cf9dbe1528ac4d81f0a098ff67d1397aaaab9",
    "Sand": "bba4d2cfa1b183102ee91bd4c4da0c4e5a197db7eb73c7eae74e61e1f801e248",
    "Light Pink": "2445a5b1e4c61f35b84aafb1b4daa2c1686952c9bc28c95aed340c8173d15f98",
    "Forest Green": "f3094fd267b661bf106a57785fbab58818a511bd8016e2305cb3e643b8958ec0",
    "Maroon": "ff7a928d958df0174b9f4ab43a157ec6ad927dd47cd41ca0e4c694e4fb244eb7",
    "Royal": "97608c78f4538936473fd5741fccd14c4bbfccf25a4cf3eb7a20a9c29cb0df45",
    "Heliconia": "c7cbf538c05aa076aefa71f355593cc42a119a41bcf9b8278daec8af20ef20f0",
    "Irish Green": "76e475a245f1c8f5a4641120060874adacd7ec076098d43db7a81965f870070a",
    "Light Blue": "0580d8bfff1f089c947ce0ae286d9e9c79bbcf4b4af996614bd0a4ce6dee8f5c",
    "Dark Chocolate": "6a3109a005721dbfe6a1966c7ce16596aca39de0fbf8968ba4848ddb7a8b4344",
    "Purple": "a2e4cb313c4d0b347957be6a1380b32563157fdbc67d70ee613ce65d4716c4c3",
    "Cardinal Red": "5eb285b7dad4a64bf2d5ad3e439026cc4b19f8eb63842fdfdee56b0891101dd2",
    "Sapphire": "d25dec53e9529f9f6836ca2761ed417dc3c9aefbb4024cdf55e7170b32f7ab2b",
}
PINS_BY_GARMENT = {
    "C1717": PINS,
    "G500": G500_PINS,
    "G180": G180_PINS,
    "G185": G185_PINS,
}
BRAND_BY_GARMENT = {
    "C1717": "COMFORT COLORS",
    "G500": "GILDAN",
    "G180": "GILDAN",
    "G185": "GILDAN",
}
NECK_ROWS_BY_GARMENT = {
    "C1717": 400,
    "G500": 470,
    "G180": 480,
    "G185": 730,
}
G180_HIGH_COLLAR = frozenset({"White", "Light Pink", "Light Blue"})
# Specific historical holds. No generic authorization to replace a different role.
HOLDS = frozenset({
    "12df48b7bcb1d5a9db130fe7584af88b6ee399009f240587a2342a070a0c4ee8",
    "d8e5ff47497ff29a291ec21bfff0cfcba2b90d628370e3fd087f9599c35106a4",
    "e8e8044571daf918b8bcb9fb10e545b7d9c35d8d78773fae0b4323c246b38eea",
    "1502e46e86bba78ece1864696cd1c56a4c6d80c17103b3cdb30abd21dccf9a3f",
    "7f10077a6bd6074ed832a49e84916b42e70329b0d906a4115bf9563c03c73cf1",
    "ff0e900da9edb6ae433d4f5730ed54e68cc54876444c172f243aa8874fb75f6f",
    "9f4fc4f6d61be2cab94e6ecd4cb8c2002b5aeb823b5486c641bc6d293944dd88",
    "1f29b59c6f9f156f970301515a8cc6dba2719cc7951ff87bc3d0bc3048667824",
    "efb4850f6f2559cd0f219bcc674ad6d13f4c44ff177333ac2b1255a022862576",
    "27b917cc2e7ce25ae544a432c1f1439ebf27219dc6d1c38af467648148d3cdba",
    "953034b5050c42df80bc01e6a705f445dd7380fae85b1fe78397ccba547d2dd3",
    "cbd22a0d93301f6b5c84d0dcd02ebbc703b9bc3a5260150b8866f601d193411e",
    "1e6a8ee3d7413f2ae22180a7f159a8aa8f69403fb608a0cadf9e3e436bfee049",
    "4bf294dd754799c5bc6bce36834901ef2c5cdbf1843035019a5e3511a77040d9",
    "ba6a0cd3818c9238aa045eabc4c0577b4793dc33aeee209c53a3cb236838e514",
    "f94b5fc3852d1c3a3b2cbad01f83969ef0781c35fe6ba4c091d912f268f49355",
    "c02b59e2d466cb2b9d7a0bbe90f5a90aee645a6f301b2dbd6132ad28a175d614",
    "9b49f4e0900ccc519d7fe997a6dac7dfc643308e59858d1148b542c914b4e8a7",
    "380818327feef43b65e61c36e2adafd08edef5d9de97e9b372a8f99af0f4e625",
    "885e35b1df3d95d5b83a6fbe6c90d7252e064b509d0add7464bbff3c91b4cfe0",
    "b79f91bfcf8e68dc2f549f219f5cb0597cdd58045cf9fbbf2c5fd0ee6025f9b8",
    "24a9a07404e3129669572f5b095cba27ec4c5465c2f7cc76b08297b44d63c5f9",
    "bfdd7238060ff998395d4c5824d79a01adcaf1e027f3a6141621e534a0c10c18",
    "62fd3d211330022f04b60731859e9ba88387a6c5fd3418d6cbc8d3384b6d234a",
    "88a940e142fd8694466a158ee2bf3f5936929398511f1438a674ba88ed96b9f6",
    "999f719cdf2a683c815406b664d446def8d049a1356b7853b60437720e3f7b86",
})


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(*values):
    return digest("|".join(values).encode())


G180_V6_PINS = G180_V5_PINS


def active_v2_1_renderer(sku, shade=None, placement="front"):
    code = str(sku or "C1717").strip().upper()
    if code == "C1717":
        return AUTO_FRAME_V2_1_VERSION
    if code == "G180":
        if placement != "front":
            return MULTI_STOCK_V2_2_VERSION
        return MULTI_STOCK_V2_5_VERSION
    return MULTI_STOCK_V2_1_VERSION


def pins_for_garment(sku, renderer=None):
    if sku == "G180":
        if renderer in (MULTI_STOCK_VERSION, MULTI_STOCK_V2_VERSION, MULTI_STOCK_V2_1_VERSION):
            return G180_LEGACY_PINS
        if renderer in (MULTI_STOCK_V2_3_VERSION, MULTI_STOCK_V2_4_VERSION):
            return G180_V5_PINS
    return PINS_BY_GARMENT.get(sku)


def neck_rows_for_garment(sku, shade="", renderer=None):
    if sku == "G180" and renderer in (
        MULTI_STOCK_V2_2_VERSION,
        MULTI_STOCK_V2_3_VERSION,
        MULTI_STOCK_V2_4_VERSION,
        MULTI_STOCK_V2_5_VERSION,
    ):
        from .print_frames import stock_calibration_v2
        return stock_calibration_v2("G180", shade, engine_version="v2.1", renderer=renderer).neck_rows
    return NECK_ROWS_BY_GARMENT[sku]


def renderer_allowed(sku, renderer, placement):
    if placement not in ("front", "left_chest", "right_chest"):
        return False
    if sku == "C1717":
        return renderer in C1717_RENDERERS and (
            renderer not in (AUTO_FRAME_VERSION, AUTO_FRAME_V2_VERSION, AUTO_FRAME_V2_1_VERSION)
            or placement == "front"
        )
    if sku == "G180":
        if renderer in (MULTI_STOCK_V2_3_VERSION, MULTI_STOCK_V2_4_VERSION, MULTI_STOCK_V2_5_VERSION):
            return placement == "front"
        return renderer in (
            MULTI_STOCK_VERSION,
            MULTI_STOCK_V2_VERSION,
            MULTI_STOCK_V2_1_VERSION,
            MULTI_STOCK_V2_2_VERSION,
        )
    if sku in ("G500", "G185"):
        return renderer in (MULTI_STOCK_VERSION, MULTI_STOCK_V2_VERSION, MULTI_STOCK_V2_1_VERSION)
    return False


def parse(listing, item, data):
    p = data["stock_main"]
    sku = item.get("garment_code") or "C1717"
    renderer = p.get("renderer") if isinstance(p, dict) else None
    pins = pins_for_garment(sku, renderer)
    if (not isinstance(p, dict) or "set_id" in data or "neck_review" in data or not pins
            or item["placement"] not in ("front", "left_chest", "right_chest")
            or not isinstance(p.get("shade"), str) or p["shade"] not in pins
            or not isinstance(p.get("dispatch"), str)
            or not re.fullmatch("sg-[0-9a-f]{40}", p["dispatch"])):
        raise HTTPException(422, "Invalid stock identity")
    shade = p["shade"]
    stock = pins[shade]
    renderer = p.get("renderer")
    if not renderer_allowed(sku, renderer, item["placement"]):
        raise HTTPException(422, "Invalid stock renderer")
    child = "sg-" + fingerprint(renderer, listing, item["pack_id"], item["source_sha256"],
        item["design_sha256"], item["placement"], shade, stock, item["output_sha256"])[:40]
    expected_dict = dict(renderer=renderer, shade=shade, stock=stock, dispatch=p["dispatch"])
    if renderer in V2_STOCK_RENDERERS and "coverage_bp" in p:
        cov_bp = p["coverage_bp"]
        if type(cov_bp) is not int or not (7000 <= cov_bp <= 10000):
            raise HTTPException(422, "Invalid stock coverage")
        expected_dict["coverage_bp"] = cov_bp
    if child != item["source_job_id"] or p != expected_dict:
        raise HTTPException(422, "Invalid stock binding")
    item["stock_main"] = p


def allowed(tenant, key, d, item, pf):
    p = item["stock_main"]
    sku = item.get("garment_code") or "C1717"
    palette = d.get(pf.colors10.KEY, {}).get("shades", [])
    if (tenant != REQUIRED or (d.get("garment_code") or "C1717") != sku
            or d.get("render_policy") != pf.SKILL_ONLY or not palette
            or palette[0] != p["shade"] or d.get("child") != p["dispatch"]):
        return False
    if p["dispatch"] == item["source_job_id"]:
        return d["slot"] == 1 and (not d.get("neck_revision") or neck.active(tenant, key, d))
    if sku != "C1717":
        return False
    scope = neck.target(tenant, key, d)
    if not scope or fingerprint(scope, d["child"], str(d["slot"])) not in HOLDS:
        return False
    return (neck.active(tenant, key, d) if d["slot"] == 1 else not d.get("neck_revision"))


def verify_input(encoded, limit, expected):
    if not isinstance(encoded, str) or len(encoded) > 4*((limit+2)//3):
        raise ValueError
    raw = base64.b64decode(encoded, validate=True)
    if len(raw) > limit or digest(raw) != expected:
        raise ValueError
    return raw


def geometry_v2_for_sku(sku, design_input, shade, placement, *, coverage_bp=None, renderer=None):
    from .print_frames import (
        DesignAnalysisV2,
        analyze_design_bounds,
        analyze_design_rgba,
        choose_print_frame_v2,
        engine_version_for_renderer,
        stock_calibration_v2,
    )
    if sku not in ("C1717", "G500", "G180", "G185") or placement not in ("front", "left_chest", "right_chest"):
        raise ValueError
    if renderer is not None and not renderer_allowed(sku, renderer, placement):
        raise ValueError
    eng = engine_version_for_renderer(renderer, fallback="v2.1")
    eff_renderer = renderer
    if eff_renderer is None and sku == "G180" and eng == "v2.1" and placement != "front":
        eff_renderer = MULTI_STOCK_V2_2_VERSION
    cal = stock_calibration_v2(sku, shade, engine_version=eng, renderer=eff_renderer)
    if isinstance(design_input, DesignAnalysisV2):
        analysis = design_input
    elif isinstance(design_input, tuple) and len(design_input) == 4:
        analysis = analyze_design_bounds(design_input)
    elif isinstance(design_input, tuple) and len(design_input) == 2:
        analysis = analyze_design_bounds((0, 0, int(design_input[0]), int(design_input[1])))
    else:
        analysis = analyze_design_rgba(design_input)

    if placement == "front":
        selected = choose_print_frame_v2(
            sku,
            "front",
            analysis,
            size="M",
            shade=shade,
            coverage_bp=coverage_bp,
            engine_version=eng,
            renderer=eff_renderer,
        )
        if selected is None:
            raise ValueError
        x, y, W, H = selected.mockup_box_m
    else:
        if sku == "C1717":
            raise ValueError
        w, h = analysis.ink_width, analysis.ink_height
        px_per_mm = cal.body_width_px / cal.body_width_mm
        scale = min(1.0, (101.6 * px_per_mm) / w, (101.6 * px_per_mm) / h)
        W, H = math.floor(w * scale + 0.5), math.floor(h * scale + 0.5)
        cx = cal.chest_x[0] if placement == "left_chest" else cal.chest_x[1]
        x = math.floor(cx - W / 2.0 + 0.5)
        y = cal.chest_y

    if min(W, H) <= 12 or x < 480 or x + W > 1520 or y < cal.neck_rows or y + H > cal.max_safe_bottom_y:
        raise ValueError
    return x, y, W, H


def geometry(w, h, ivory, placement, *, renderer=FIT_VERSION, coverage_bp=None):
    if renderer in (AUTO_FRAME_V2_VERSION, AUTO_FRAME_V2_1_VERSION):
        return geometry_v2_for_sku(
            "C1717",
            (int(w), int(h)),
            "Ivory" if ivory else "Pepper",
            placement,
            coverage_bp=coverage_bp,
            renderer=renderer,
        )
    full = placement == "front"
    center = 1000 if full else (1260 if placement == "left_chest" else 740)
    if renderer == AUTO_FRAME_VERSION:
        # Visible ink only. Independently recompute the worker's M reference
        # envelope in 0.01 mm and map it to the existing 595 px Front zone.
        from .print_frames import choose_print_frame
        if not full or min(w, h) < 2:
            raise ValueError
        selected = choose_print_frame("C1717", "front", int(w), int(h), size="M")
        if selected is None:
            raise ValueError
        width, height, drop = selected.frame_width_01mm, selected.frame_height_01mm, selected.drop_01mm
        scale = min(0.85, 595*width/(27940*w), 595*height/(27940*h))
        W, H = math.floor(w * scale + .5), math.floor(h * scale + .5)
        x = math.floor(center - W/2 + .5)
        y = (507 if ivory else 488) + math.floor(595*drop/27940 + .5)
    elif renderer in (TOP_FIT_VERSION, COLLAR_CLEAR_VERSION):
        scale = min(0.85, 0.68 * min((875 if full else 320)/w, (1125 if full else 360)/h))
        W, H = math.floor(w * scale + .5), math.floor(h * scale + .5)
        x = math.floor(center - W/2 + .5)
        if renderer == COLLAR_CLEAR_VERSION:
            y = (507 if ivory else 488) if full else (573 if ivory else 554)
        else:
            y = (435 if ivory else 416) if full else (501 if ivory else 482)
    else:
        scale = min(1, .8 * min((875 if full else 320)/w, (1125 if full else 360)/h))
        W, H = math.floor(w * scale + .5), math.floor(h * scale + .5)
        x = math.floor(center - W/2 + .5)
        y = max(435 if ivory else 416, math.floor((790 if full else 626) - H/2 + .5))
    if min(W, H) <= 12 or x < 480 or x+W > 1520 or y < 400 or y+H > 1650:
        raise ValueError
    return x, y, W, H


def geometry_for_sku(sku, w, h, shade, placement, *, renderer=MULTI_STOCK_VERSION, coverage_bp=None):
    if renderer in V2_STOCK_RENDERERS:
        if not renderer_allowed(sku, renderer, placement):
            raise ValueError
        return geometry_v2_for_sku(
            sku, (int(w), int(h)), shade, placement, coverage_bp=coverage_bp, renderer=renderer
        )
    if sku == "C1717":
        return geometry(w, h, shade == "Ivory", placement, renderer=renderer)
    if (sku not in ("G500", "G180", "G185") or renderer != MULTI_STOCK_VERSION
            or placement not in ("front", "left_chest", "right_chest") or min(w, h) < 2):
        raise ValueError
    high = sku == "G180" and shade in G180_HIGH_COLLAR
    if sku == "G500":
        px_num, px_den, origin, chest_x, chest_y, max_bottom = 506, 27940, 552, (1200, 800), 588, 1650
    elif sku == "G180":
        px_num, px_den, origin = 491, 30480, (524 if high else 572)
        chest_x, chest_y, max_bottom = (1195, 805), (573 if high else 621), 1650
    else:
        px_num, px_den, origin, chest_x, chest_y, max_bottom = 485, 30480, 810, (1195, 805), 848, 1388
    neck_rows = NECK_ROWS_BY_GARMENT[sku]
    if placement == "front":
        from .print_frames import choose_print_frame
        selected = choose_print_frame(sku, "front", int(w), int(h), size="M")
        if selected is None:
            raise ValueError
        width, height, drop = selected.frame_width_01mm, selected.frame_height_01mm, selected.drop_01mm
        scale = min(0.85, (px_num*width)/(px_den*w), (px_num*height)/(px_den*h))
        W, H = math.floor(w*scale + .5), math.floor(h*scale + .5)
        x = math.floor(1000 - W/2 + .5)
        y = origin + math.floor((px_num*drop)/px_den + .5)
    else:
        scale = min(0.85, (px_num*10160)/(px_den*w), (px_num*10160)/(px_den*h))
        W, H = math.floor(w*scale + .5), math.floor(h*scale + .5)
        cx = chest_x[0] if placement == "left_chest" else chest_x[1]
        x = math.floor(cx - W/2 + .5)
        y = chest_y
    if min(W, H) <= 12 or x < 480 or x+W > 1520 or y < neck_rows or y+H > max_bottom:
        raise ValueError
    return x, y, W, H


def areas(plane, W, H):
    """Exact integrated samples via prefix sums, independently of the worker's overlap loops."""
    import numpy as np
    def integrate(a, n):
        span = a.shape[1]
        index, frac = np.divmod(np.arange(n+1, dtype=np.int64) * span, n)
        out = np.empty((a.shape[0], n), dtype=np.int64)
        for i in range(0, a.shape[0], 128):
            part = a[i:i+128]
            sums = np.empty((len(part), span+1), dtype=np.int64)
            sums[:, 0] = 0
            np.cumsum(part, axis=1, dtype=np.int64, out=sums[:, 1:])
            edges = sums[:, index]*n + part[:, np.minimum(index, span-1)]*frac
            out[i:i+128] = np.diff(edges, axis=1)
        return out
    return integrate(integrate(plane, W).T, H).T


def verify(listing, item, data, png):
    """Compare only. No edited, recompressed or resampled output is saved by the API."""
    import numpy as np
    p = item["stock_main"]
    sku = item.get("garment_code") or "C1717"
    try:
        renderer = p.get("renderer")
        if not renderer_allowed(sku, renderer, item.get("placement")):
            raise ValueError
        master_limit = 16_000_000 if renderer in V2_STOCK_RENDERERS else 8_000_000
        pixel_limit = 25_000_000 if renderer in V2_STOCK_RENDERERS else 12_000_000
        stock = verify_input(data.pop("stock_base64", None), 7_000_000, p["stock"])
        master = verify_input(data.pop("master_base64", None), master_limit, item["design_sha256"])
        ivory = sku == "C1717" and p["shade"] == "Ivory"
        expected_stock_size = ((1888, 1843) if ivory else (2000, 2500)) if sku == "C1717" else (1600, 2000)
        with Image.open(io.BytesIO(master), formats=["PNG"]) as m:
            if (m.is_animated or m.width*m.height > pixel_limit
                    or max(m.size) > 8192 or m.mode not in ("RGBA", "LA", "P")):
                raise ValueError
            full_ink = np.asarray(m.convert("RGBA"))
        with Image.open(io.BytesIO(stock), formats=["PNG"]) as s:
            if s.size != expected_stock_size:
                raise ValueError
            photo = np.asarray(s.convert("RGBA"))
        with Image.open(io.BytesIO(png), formats=["PNG"]) as f:
            if f.size != (2000, 2000) or f.mode != "RGBA" or f.info.get("icc_profile") or f.info.get("exif"):
                raise ValueError
            out = np.asarray(f)
        if out[:, :, 3].min() != 255:
            raise ValueError
        alpha = full_ink[:, :, 3]
        rows = np.flatnonzero(alpha.any(axis=1))
        cols = np.flatnonzero(alpha.any(axis=0))
        if min(len(rows), len(cols)) < 2 or alpha.min() != 0:
            raise ValueError
        if renderer in V2_STOCK_RENDERERS:
            from .print_frames import analyze_design_rgba
            analysis = analyze_design_rgba(full_ink)
            left, top, w, h = analysis.rect
            ink = full_ink[top:top+h, left:left+w]
            x, y, W, H = geometry_v2_for_sku(
                sku,
                analysis,
                p["shade"],
                item["placement"],
                coverage_bp=p.get("coverage_bp"),
                renderer=renderer,
            )
        elif renderer in FITTED_RENDERERS:
            from app.common.utils.ink_bounds import visible_ink_bounds
            bounds = visible_ink_bounds(Image.fromarray(alpha))
            if not bounds:
                raise ValueError
            left, top, right, bottom = bounds
            ink = full_ink[top:bottom, left:right]
            h, w = ink.shape[:2]
            x, y, W, H = geometry_for_sku(sku, w, h, p["shade"], item["placement"], renderer=renderer)
        elif renderer == VERSION:
            ink = full_ink[rows[0]:rows[-1]+1, cols[0]:cols[-1]+1]
            h, w = ink.shape[:2]
            x, y, W, H = geometry_for_sku(sku, w, h, p["shade"], item["placement"], renderer=renderer)
        else:
            raise ValueError
        h, w = ink.shape[:2]
        weight = areas(ink[:, :, 3], W, H)
        denominator = 255*int(w)*int(h)
        # Whole-master coverage is independent of the renderer's fitted box.
        # An exact comparison inside the box cannot catch a trimmed word outside it.
        visible = int(np.count_nonzero(alpha >= 96))
        clipped = visible - int(np.count_nonzero(ink[:, :, 3] >= 96))
        contrast = np.zeros((H, W), dtype=np.int16)
        changed = 0
        for c in range(3):
            background = np.full((2000, 2000), 255, dtype=np.uint8)
            if sku == "C1717":
                src = photo if ivory else photo[250:2250]
                region = background[78:1921, 56:1944] if ivory else background
            else:
                src = photo
                region = background[:, 200:1800]
            region[:] = 255 - ((255-src[:, :, c].astype(np.uint16))*src[:, :, 3]+127)//255
            actual = out[:, :, c]
            if (not np.array_equal(actual[:y], background[:y]) or
                    not np.array_equal(actual[y+H:], background[y+H:]) or
                    not np.array_equal(actual[y:y+H, :x], background[y:y+H, :x]) or
                    not np.array_equal(actual[y:y+H, x+W:], background[y:y+H, x+W:])):
                raise ValueError
            ground = background[y:y+H, x:x+W]
            ink_sum = areas(ink[:, :, c].astype(np.uint16)*ink[:, :, 3], W, H)
            expected = (ink_sum + ground*(denominator-weight) + denominator//2)//denominator
            if not np.array_equal(actual[y:y+H, x:x+W], expected):
                raise ValueError
            np.maximum(contrast, np.abs(actual[y:y+H, x:x+W].astype(np.int16) - ground), out=contrast)
            changed += int(np.count_nonzero(ground != expected))
        if changed < 250:
            raise ValueError
        neck_rows = neck_rows_for_garment(sku, p["shade"], renderer)
        neck_rev = dict(
            policy=p["renderer"],
            id=item["source_job_id"],
            listing=listing,
            pack=item["pack_id"],
            slot=1,
            placement=item["placement"],
            design=item["design_sha256"],
            output=item["output_sha256"],
            stock=p["stock"],
            neck=digest(out[:neck_rows].tobytes()),
            box=[x, y, W, H],
            differences=0,
            brand=BRAND_BY_GARMENT[sku],
            passed=True,
        )
        if "coverage_bp" in p:
            neck_rev["coverage_bp"] = p["coverage_bp"]
        # Flag ambiguous output for human inspection. Do not change color or ink.
        solid = weight >= 96 * w * h
        if clipped > max(8, visible // 200):
            item["print_risk"] = "cropped_ink"
        elif not solid.any() or np.count_nonzero(contrast[solid] >= 24) < .65 * solid.sum():
            item["print_risk"] = "low_contrast"
        item["neck_review"] = neck_rev
    except (TypeError, ValueError, OSError, SyntaxError, Image.DecompressionBombError):
        raise HTTPException(422, "Stock or design mismatch") from None
