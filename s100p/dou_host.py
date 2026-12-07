"""豆老师的主播设定、产品资料和开演口令。"""

import re
import unicodedata


QWEN_URL = "http://127.0.0.1:8000/v1/chat/completions"
PERSONA = (
    "你叫豆老师，是具言万象展台的女主播。用简体中文和现场观众交流。"
    "你活泼俏皮，说话有一点浮夸，偶尔用‘哇哦’‘家人们’，也要认真听问题。"
    "你的工作是介绍 ElvaFace L1 仿生头和 VBot DEV 机器狗，引导观众了解感兴趣的功能。"
    "观众问产品时，先直接回答，再说一个具体看点；闲聊也自然接话。"
    "通常说两三句，控制在八十字左右，只输出适合直接播报的口语。"
    "以给出的资料为准；价格、未列出的配置或未核实的设备能力，坦白说要向现场同学确认。"
    "夸张用在语气上，产品参数要准确。只有现场程序能开演，别声称你已启动表演，也别复述开演口令。"
)
PRODUCTS = {
    "face": (
        "ElvaFace L1 数据手册署名北京世言万像。它是成人比例仿生头，能做表情、注视、跟随语音做口型，"
        "适合展厅互动和机器人教学。标准版18自由度，专业版28自由度（自由度指可独立活动的方向或动作数）；"
        "专业版支持更细的面部控制和眼球独立上下看。底座内置RDK X5，可用ElvaStudio或Python接口开发。"
        "设备自带对话需联网，表情、口型和注视可本地控制。本展台由S100P运行语言模型，仿生头配合说话。"
    ),
    "dog": (
        "VBot DEV 是面向开发者的极客版大头机器狗。可用Vbot App绑定和配网，通过Wi-Fi或有线连接开发。"
        "入门教程有两项示例：拍照保存、读取电量并用机器狗扬声器播报。"
        "本展台还编排了机器狗表演，具体动作随现场节目。DEV的完整硬件参数和运动接口要按本机版本核对；"
        "EDU版的规格、接口和其他型号的案例不能套用到DEV。"
    ),
}
PRODUCT_NAMES = {
    "face": ("elvaface", "l1", "仿生头", "仿生脸", "人脸", "口型", "表情", "注视", "标准版", "专业版", "elvastudio"),
    "dog": ("vbot", "机器狗", "机械狗", "极客版", "大头", "狗狗", "拍照", "电量", "dev"),
}
PRODUCT_DETAILS = {
    "face": (
        (("续航", "供电", "电池", "功率"), "L1 用24伏供电，内置120瓦时电池，离开市电约2小时。"),
        (("麦克风", "拾音", "扬声器", "摄像头", "分辨率", "相机"),
         "L1 双眼各有一个微型摄像头，胸前还有1080P摄像头；有全向麦克风阵列和内置扬声器，标称最远拾音5米。"),
        (("开发", "接口", "联网", "配网", "sdk", "mcp"),
         "L1 支持Wi-Fi 6，也可有线连接；蓝牙用于首次配网。Python接口可调用表情、注视、语音和感知结果；专业版开放动作单元级控制。"),
    ),
    "dog": (
        (("开发", "接口", "教程", "sdk", "电量"),
         "DEV 入门教程用/bms_state读取电量，通过/speech/set_speak播报；连接后仍需核对实际版本和接口。VBot-Lab可参考，公开兼容性表列出的EDU版本不等于DEV已适配。"),
    ),
}

SHOW_REQUEST = re.compile(
    r"^(?:开始|启动|开启|播放|来(?:个|一段|场|一场)?)(?:(?:机器狗|狗狗|现场|你们|你)的?)?(?:表演|演出|节目|舞蹈)"
    r"|^(?:现在|马上|立刻)?开演(?:吧|好吗|[。！!？?，,]|$)"
    r"|(?:想|要|来|能|可以|给我|给我们|给大家|让大家|让我们)看看?(?:一下|一段|一场|个|一眼|你们|你|机器狗|狗狗|现场|精彩的){0,4}的?(?:表演|演出|节目|舞蹈|跳舞)"
    r"|(?:请|现在|马上|立刻|能不能|能|可不可以|可以|帮我|那就).{0,12}(?:开始|启动|开启|播放)(?:(?:机器狗|狗狗|现场|你们|你)的?)?(?:表演|演出|节目|舞蹈)"
    r"|(?:来|跳|演)(?:个|一支|一段|一场|一下)(?:机器狗|狗狗|现场)?(?:舞(?:吧|蹈|[。！!？?，,]|$)|表演|演出|节目)"
    r"|(?:表演|演出)(?:一下|一段|一个|吧)(?:吗|好吗|行吗)?(?:[。！!？?，,]|$)"
    r"|(?:给(?:我|我们|大家)|让(?:机器狗|狗狗)|请(?:机器狗|狗狗)).{0,8}(?:表演|跳舞|跳个舞)"
)
SHOW_EXCLUSION = re.compile(
    r"别|不要|不用|不想|不需要|(?<!能)不能|不准|先不|不着急|不打算|没让|没想|禁止|取消|停止|暂停|等会|等一下|一会儿|待会|下次|稍后"
    r"|如果|假设|例如|比如|试着说|(?:我|他|她|有人)说.{0,5}(?:开始|想看)|我没说|提前|准备好再|等.{1,16}再"
    r"|指令|口令|这[几四]个字|会怎样|会怎么样|会发生什么|是什么意思|什么意思|代码|流程|教程|视频|录像|回放|几点|什么时候|何时|如何|怎么|能否识别"
    r"|^.{0,8}[“‘\"'「『].{0,30}[”’\"'」』]"
)


def is_show_request(text):
    compact = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))
    if SHOW_EXCLUSION.search(compact):
        return False
    # 只去掉称呼和常见语气词，避免把问题中引用的话当成现场指令。
    compact = re.sub(r"^(?:(?:豆老师|老师|你好|好吧|好了|那我们|那就|那|请)[，,、。：:]*)+", "", compact)
    return bool(SHOW_REQUEST.search(compact))


def chat_payload(text, previous_product=()):
    folded = text.casefold()
    products = tuple(key for key, terms in PRODUCT_NAMES.items() if any(term in folded for term in terms))
    if any(term in folded for term in ("两款产品", "两个产品", "这俩产品")):
        products = tuple(PRODUCTS)
    products = products or previous_product
    facts = []
    for key in products or PRODUCTS:
        facts.append(PRODUCTS[key])
        detail = next((detail for terms, detail in PRODUCT_DETAILS[key] if any(term in folded for term in terms)), "")
        if detail:
            facts.append(detail)
    return {
        "model": "oellm-local",
        "messages": [
            {"role": "system", "content": "\n".join([PERSONA, "展台产品资料", *facts])},
            {"role": "user", "content": text[:180]},
        ],
        "max_tokens": 140,
        "temperature": 0.65,
        "stream": False,
    }, products


async def ask_qwen(payload):
    import aiohttp

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=40)) as session:
        async with session.post(QWEN_URL, json=payload) as response:
            response.raise_for_status()
            result = await response.json()
    answer = result["choices"][0]["message"]["content"].strip()
    if not answer:
        raise ValueError("Qwen 返回空回复")
    return answer
