import os
import discord
import random
import asyncio
from discord.ext import tasks
from discord.ext import commands
from dotenv import load_dotenv
import datetime
import google.generativeai as genai


load_dotenv()
TOKEN = os.getenv("DISCORD_BOT_TOKEN")

#ai 제미나이 2.0 flash사용.
genai.configure(api_key=os.getenv("GEMINI_API_KEY"))
gemini_model = genai.GenerativeModel("gemini-2.0-flash")

intents = discord.Intents.default()
intents.message_content = True
intents.guilds = True
intents.members = True

bot = commands.Bot(command_prefix='!', intents=intents)

# 게임 채널 이름 저장 (서버별로 dict 관리)
game_channels = {}  # {guild_id: {'market': id, 'commands': id, 'news': id}}

# 뉴스 데이터 저장 (guild_id 별 리스트)
news_data = {}  # {guild_id: [{'stock': 'A', 'trend': 1, 'percent': 50, 'news_text': '호황 : A', 'applied': False}, ...]}


@bot.event
async def on_ready():
    print(f"✅ 봇 로그인: {bot.user}")
    update_stock_prices.start()
    generate_news_loop.start()


# 총 잠금 증거금 계산 함수
def get_total_locked_margin(data):
    return sum(data.get("locked_margin_per_stock", {}).values())

#유저 초기화 함수
def init_user(guild_id, user_id):
    if guild_id not in user_data:
        user_data[guild_id] = {}
    if user_id not in user_data[guild_id]:
        user_data[guild_id][user_id] = {
            "money": 100000,  # 초기 현금 예시
            "stocks": {},
            "short_positions": {}
        }


def is_guild_owner():
    async def predicate(ctx):
        return ctx.author == ctx.guild.owner
    return commands.check(predicate)

# 변동 범위 예시: ±5% 이내 랜덤 변화
def fluctuate_price(price):
    change_percent = random.uniform(-0.05, 0.05)  # -5% ~ +5%
    new_price = int(price * (1 + change_percent))
    return max(new_price, 1)  # 가격은 최소 1원 이상

# 뉴스 생성 함수
# 뉴스 생성 함수 수정: is_fake 플래그 반환 포함
# ai제미나이 추가.
def generate_news_for_stock(stock_name):
    is_fake = random.random() < 0.35  # 35% 확률 가짜 뉴스

    real_trend = random.choice([1, -1])
    if is_fake:
        actual_trend = -real_trend
    else:
        actual_trend = real_trend

    r = random.random()
    if r < 0.7:
        percent = random.randint(10, 25)
    elif r < 0.95:
        percent = random.randint(30, 40)
    else:
        percent = random.randint(50, 100)

    trend_text = "호황" if real_trend == 1 else "불황"

    # Gemini API 호출
    prompt = f"""
    {stock_name} 주식이 현재 {trend_text}입니다.
    이 상황을 묘사하는 적당한 뉴스거리 하나로 섞어서 한국어로 작성하되,
    100자 이내로 해주세요.
    """
    try:
        response = gemini_model.generate_content(prompt)
        news_text = response.text.strip()
    except Exception as e:
        news_text = f"{trend_text} : {stock_name} (AI 생성 실패)"

    return {
        "stock": stock_name,
        "trend": actual_trend,
        "percent": percent,
        "news_text": news_text,
        "applied": False,
        "is_fake": is_fake
    }

# 자동 마진콜 함수
async def auto_margin_call():
    for guild_id, users in user_data.items():
        for user_id, data in users.items():
            short_positions = data.get("short_positions", {})
            short_price_per_stock = data.get("short_price_per_stock", {})
            if not short_positions:
                continue

            for stock, qty in list(short_positions.items()):
                current_price = stock_prices.get(stock, 0)
                short_price = short_price_per_stock.get(stock, 0)
                if short_price == 0:
                    short_price = current_price

                profit_loss = (short_price - current_price) * qty  # 양수 이익, 음수 손해
                locked_margin = data["locked_margin_per_stock"].get(stock, 0)

                # 손해가 증거금을 초과할 때만 자동청산
                if profit_loss < 0 and abs(profit_loss) > locked_margin:
                    loss = abs(profit_loss)
                    excess_loss = loss - locked_margin

                    # 증거금 초과 손실만큼 현금 차감
                    data["money"] -= excess_loss

                    # 공매도 포지션 제거
                    data["short_positions"][stock] -= qty
                    if data["short_positions"][stock] <= 0:
                        del data["short_positions"][stock]

                    # 진입가격 및 증거금 데이터 삭제
                    if stock in short_price_per_stock:
                        del data["short_price_per_stock"][stock]
                    if stock in data["locked_margin_per_stock"]:
                        del data["locked_margin_per_stock"][stock]

                    # 알림 전송
                    guild = bot.get_guild(guild_id)
                    if guild:
                        member = guild.get_member(user_id)
                        if member:
                            channel = None
                            if guild_id in game_channels and 'news' in game_channels[guild_id]:
                                channel = guild.get_channel(game_channels[guild_id]['news'])
                            if not channel:
                                for ch in guild.text_channels:
                                    if ch.permissions_for(guild.me).send_messages:
                                        channel = ch
                                        break
                            if channel:
                                await channel.send(
                                    f"⚠️ {member.mention}님의 공매도 포지션이 마진콜로 인해 강제 청산되었습니다. "
                                    f"증거금 초과 손실분 {excess_loss}원만큼 현금에서 차감되었습니다."
                                )


@tasks.loop(minutes=20)  # 20분마다
async def generate_news_loop():
    now = datetime.datetime.utcnow() + datetime.timedelta(hours=9)
    time_str = now.strftime("%Y-%m-%d %H:%M:%S")

    for guild_id in game_channels.keys():
        if guild_id not in news_data:
            news_data[guild_id] = []

        new_news_list = []
        for stock in stock_prices.keys():
            news = generate_news_for_stock(stock)
            new_news_list.append(news)
        
        news_data[guild_id] = new_news_list

        guild = bot.get_guild(guild_id)
        if not guild:
            continue
        news_ch = guild.get_channel(game_channels[guild_id]['news'])
        if not news_ch:
            continue
        
        lines = [f"📰 뉴스 업데이트 ({time_str} 기준)"]
        for news in new_news_list:
            lines.append(f"- {news['news_text']}")

        await news_ch.send("\n".join(lines))


# 시세 업데이트 루프 (5분마다 실행)
@tasks.loop(minutes=5)
async def update_stock_prices():
    fake_news_messages_per_guild = {}  # guild_id 별 가짜 뉴스 메시지 목록 저장

    for stock in stock_prices:
        old_price = stock_prices[stock]

        total_percent_change = 0
        for guild_id, news_list in news_data.items():
            for news in news_list:
                if news['stock'] == stock and not news['applied']:
                    total_percent_change += news['trend'] * (news['percent'] / 100)
                    news['applied'] = True

                # 정정보도는 적용 여부와 별개로, 가짜 뉴스이고 아직 정정 안내 안 보냈을 때만
                if news.get('is_fake', False) and not news.get('fake_news_corrected', False):
                    if guild_id not in fake_news_messages_per_guild:
                        fake_news_messages_per_guild[guild_id] = []

                    # Gemini 정정 뉴스 생성 (생략, 위에서 설명한대로)
                    correction_prompt = f"""
                    이전 뉴스 '{news['news_text']}'는 오보였습니다.
                    사실과 반대 내용을 담은 정정 뉴스 문장을
                    한국어로 100자 이내로 작성해주세요.
                    """
                    try:
                        correction_res = gemini_model.generate_content(correction_prompt)
                        correction_text = correction_res.text.strip()
                    except Exception:
                        correction_text = f"{news['stock']} 종목 뉴스는 오보였습니다."

                    fake_news_messages_per_guild[guild_id].append(correction_text)
                    news['fake_news_corrected'] = True  # 정정 뉴스 보냈음 표시

        base_change = random.uniform(-0.05, 0.07)
        combined_change = base_change + total_percent_change

        new_price = int(old_price * (1 + combined_change))
        stock_prices[stock] = max(new_price, 1)

    now = datetime.datetime.utcnow() + datetime.timedelta(hours=9)
    time_str = now.strftime("%Y-%m-%d %H:%M:%S")

    # 시세 채널에 시세 전송
    for guild_id, channels in game_channels.items():
        guild = bot.get_guild(guild_id)
        if not guild:
            continue
        market_ch = guild.get_channel(channels['market'])
        if not market_ch:
            continue

        lines = [f"📈 주식 시세 ({time_str} 기준):"]
        for name, price in stock_prices.items():
            lines.append(f"- {name}: {price}원")

        await market_ch.send("\n".join(lines))

    # 가짜 뉴스 후속 알림 전송
    for guild_id, fake_msgs in fake_news_messages_per_guild.items():
        guild = bot.get_guild(guild_id)
        if not guild:
            continue
        news_ch = guild.get_channel(game_channels[guild_id]['news'])
        if not news_ch:
            continue

        lines = ["⚠️뉴스 정정 안내:"]
        lines.extend(fake_msgs)
        await news_ch.send("\n".join(lines))

    await auto_margin_call()

@bot.command()
@is_guild_owner()
async def start(ctx):
    guild = ctx.guild
    if guild.id in game_channels:
        await ctx.send("이미 게임이 시작된 서버입니다.")
        return

    overwrites_readonly = {
        guild.default_role: discord.PermissionOverwrite(read_messages=True, send_messages=False),
        guild.me: discord.PermissionOverwrite(read_messages=True, send_messages=True)
    }
    overwrites_commands = {
        guild.default_role: discord.PermissionOverwrite(read_messages=True, send_messages=True),
        guild.me: discord.PermissionOverwrite(read_messages=True, send_messages=True)
    }
    overwrites_news = {
        guild.default_role: discord.PermissionOverwrite(read_messages=True, send_messages=False),
        guild.me: discord.PermissionOverwrite(read_messages=True, send_messages=True)
    }

    category = await guild.create_category("주식게임")

    market_channel = await guild.create_text_channel("📈-주식-시세", overwrites=overwrites_readonly, category=category)
    commands_channel = await guild.create_text_channel("💻-명령어", overwrites=overwrites_commands, category=category)
    news_channel = await guild.create_text_channel("📰-뉴스", overwrites=overwrites_news, category=category)

    game_channels[guild.id] = {
        'market': market_channel.id,
        'commands': commands_channel.id,
        'news': news_channel.id
    }

    await ctx.send(f"게임 채널 생성 완료!\n주식 시세: {market_channel.mention}\n명령어: {commands_channel.mention}\n뉴스: {news_channel.mention}")

@bot.command()
@is_guild_owner()
async def end(ctx):
    guild = ctx.guild
    if guild.id not in game_channels:
        await ctx.send("게임이 시작된 서버가 아닙니다.")
        return

    channels = game_channels[guild.id]
    for ch_id in channels.values():
        ch = guild.get_channel(ch_id)
        if ch:
            await ch.delete()

    # 삭제한 카테고리도 제거
    for cat in guild.categories:
        if cat.name == "주식게임":
            await cat.delete()

    del game_channels[guild.id]
    await ctx.send("게임 채널 모두 삭제하고 게임을 종료했습니다.")

@bot.event
async def on_message(message):
    # 봇 자기 메시지 무시
    if message.author == bot.user:
        return

    # 서버에 게임이 시작된 경우
    guild_id = message.guild.id if message.guild else None
    if guild_id in game_channels:
        commands_ch_id = game_channels[guild_id]['commands']
        # 명령어 채널에서만 명령어 인식, 단 !start, !end는 어느 채널에서든 가능
        if message.content.startswith('!'):
            if message.channel.id == commands_ch_id or message.content.startswith('!start') or message.content.startswith('!end'):
                await bot.process_commands(message)
            else:
                # 명령어 채널 외 채널에서 명령어 입력 무시
                await message.channel.send(f"❌ 명령어는 {bot.get_channel(commands_ch_id).mention} 채널에서만 사용할 수 있습니다.")
                return
    else:
        # 게임 시작 안된 서버는 !start, !end만 허용
        if message.content.startswith('!start') or message.content.startswith('!end'):
            await bot.process_commands(message)
        else:
            # 그 외 명령어 무시
            return
        
user_data = {}  # {guild_id: {user_id: {"money": int, "stocks": {종목명: 수량}}}}

# 초기 주식 가격 (임의 설정)
stock_prices = {
    "태성테크": 1000,
    "서진건축": 500,
    "희용전자": 1500
}

# 유저 초기화 함수 수정
def init_user(guild_id, user_id):
    if guild_id not in user_data:
        user_data[guild_id] = {}
    if user_id not in user_data[guild_id]:
        user_data[guild_id][user_id] = {
            "money": 100000,  # 초기 현금 예시
            "stocks": {},
            "short_positions": {},
            "locked_margin_per_stock": {},  # 종목별 증거금 관리
        }


# !money 명령어
@bot.command()
async def money(ctx):
    guild_id = ctx.guild.id
    user_id = ctx.author.id
    init_user(guild_id, user_id)
    data = user_data[guild_id][user_id]

    money = data["money"]
    stocks = data["stocks"]
    shorts = data.get("short_positions", {})
    locked_margin = get_total_locked_margin(data)

    total_stock_value = sum(stock_prices.get(stock, 0) * qty for stock, qty in stocks.items())
    total_short_value = sum(stock_prices.get(stock, 0) * qty for stock, qty in shorts.items())
    total_assets = money + total_stock_value - total_short_value

    stock_summary = ", ".join(f"{k}: {v}주" for k, v in stocks.items()) if stocks else "보유 주식 없음"
    short_summary = ", ".join(f"{k}: {v}주" for k, v in shorts.items()) if shorts else "공매도 없음"

    await ctx.send(
        f"💰 {ctx.author.mention}님의 현재 자산\n"
        f"현금: {int(money)}원\n"
        f"보유 주식: {stock_summary}\n"
        f"공매도 포지션: {short_summary}\n"
        f"공매도 증거금 잠금 총합: {int(locked_margin)}원\n"
        f"총 자산 가치: {int(total_assets)}원"
    )

@bot.command()
async def buy(ctx, amount: int, stock_name: str):
    guild_id = ctx.guild.id
    user_id = ctx.author.id
    init_user(guild_id, user_id)
    stock_name = stock_name.upper()

    try:
        amount = int(amount)
    except ValueError:
        await ctx.send("❌ 구매 수량은 숫자여야 합니다. 예) `!buy 3 A`")
        return

    if amount <= 0:
        await ctx.send("❌ 구매 수량은 1 이상이어야 합니다.")
        return

    if stock_name not in stock_prices:
        await ctx.send(f"❌ '{stock_name}' 종목은 존재하지 않습니다.")
        return

    price = stock_prices[stock_name]
    total_cost = price * amount
    data = user_data[guild_id][user_id]

    if data["money"] < total_cost:
        await ctx.send(f"❌ 현금이 부족합니다. 총 비용: {total_cost}원, 현재 현금: {data['money']}원")
        return

    data["money"] -= total_cost
    data["stocks"][stock_name] = data["stocks"].get(stock_name, 0) + amount
    await ctx.send(f"✅ {stock_name} 주식 {amount}주 매수 완료! 남은 현금 {data['money']}원")

@bot.command()
async def sell(ctx, amount: int, stock_name: str):
    guild_id = ctx.guild.id
    user_id = ctx.author.id
    init_user(guild_id, user_id)
    stock_name = stock_name.upper()

    try:
        amount = int(amount)
    except ValueError:
        await ctx.send("❌ 구매 수량은 숫자여야 합니다. 예) `!buy 3 A`")
        return

    if amount <= 0: 
        await ctx.send("❌ 판매 수량은 1 이상이어야 합니다.")
        return

    data = user_data[guild_id][user_id]
    owned = data["stocks"].get(stock_name, 0)

    if owned < amount:
        await ctx.send(f"❌ {stock_name} 주식을 {amount}주 팔려고 하지만, 보유량은 {owned}주입니다.")
        return

    price = stock_prices.get(stock_name, 0)
    data["stocks"][stock_name] -= amount
    if data["stocks"][stock_name] == 0:
        del data["stocks"][stock_name]
    data["money"] += price * amount
    await ctx.send(f"✅ {stock_name} 주식 {amount}주 매도 완료! 현재 현금 {data['money']}원")

# !rank 명령어
@bot.command()
async def rank(ctx):
    guild_id = ctx.guild.id
    if guild_id not in user_data:
        await ctx.send("게임이 시작되지 않았거나 아직 유저 데이터가 없습니다.")
        return

    ranking = []
    for user_id, data in user_data[guild_id].items():
        total_short_value = sum(stock_prices.get(stock, 0) * qty for stock, qty in data.get("short_positions", {}).items())
        total_stock_value = sum(stock_prices.get(stock, 0) * qty for stock, qty in data.get("stocks", {}).items())

        total_assets = data["money"] + total_stock_value - total_short_value
        ranking.append((user_id, total_assets))

    ranking.sort(key=lambda x: x[1], reverse=True)

    lines = []
    for i, (user_id, total) in enumerate(ranking[:10], 1):
        member = ctx.guild.get_member(user_id)
        name = member.display_name if member else f"알 수 없는 유저({user_id})"
        lines.append(f"{i}. {name} - 총 자산: {int(total)}원")

    await ctx.send("🏆 서버 내 자산 랭킹 Top 10\n" + "\n".join(lines))

@bot.command()
async def stock(ctx):
    lines = ["📊 현재 구매 가능한 주식 목록 및 가격:"]
    for name, price in stock_prices.items():
        lines.append(f"- {name}: {price}원")
    await ctx.send("\n".join(lines))

# 공매도 명령어
@bot.command()
async def short(ctx, amount: int, stock_name: str):
    guild_id = ctx.guild.id
    user_id = ctx.author.id
    init_user(guild_id, user_id)
    stock_name = stock_name.upper()

    if amount <= 0:
        await ctx.send("❌ 공매도 수량은 1 이상이어야 합니다.")
        return

    if stock_name not in stock_prices:
        await ctx.send(f"❌ '{stock_name}' 종목은 존재하지 않습니다.")
        return

    price = stock_prices[stock_name]
    total_value = price * amount
    margin_required = total_value * 0.5  # 50% 증거금 요구
    data = user_data[guild_id][user_id]

    if data["money"] < margin_required:
        await ctx.send(f"❌ 공매도 증거금 부족: 최소 {int(margin_required)}원이 필요합니다. 현재 현금: {data['money']}원")
        return

    # 증거금 차감
    data["money"] -= margin_required

    # 종목별 증거금 누적
    locked = data["locked_margin_per_stock"].get(stock_name, 0)
    data["locked_margin_per_stock"][stock_name] = locked + margin_required

    # 공매도 포지션 증가
    short_qty = data["short_positions"].get(stock_name, 0)
    data["short_positions"][stock_name] = short_qty + amount

    # 공매도 시점 가격 저장
    short_price = data.get("short_price_per_stock", {}).get(stock_name, 0)
    new_avg_price = 0
    if short_price == 0:
        new_avg_price = price
    else:
        prev_qty = short_qty
        new_avg_price = (short_price * prev_qty + price * amount) / (prev_qty + amount)
    data.setdefault("short_price_per_stock", {})[stock_name] = new_avg_price

    await ctx.send(f"✅ {stock_name} 주식 {amount}주 공매도 완료! 증거금 {int(margin_required)}원 차감, 현재 현금 {data['money']}원")

@bot.command()
async def cover(ctx, stock_name: str):
    guild_id = ctx.guild.id
    user_id = ctx.author.id
    init_user(guild_id, user_id)
    stock_name = stock_name.upper()

    data = user_data[guild_id][user_id]
    shorted = data["short_positions"].get(stock_name, 0)

    if shorted == 0:
        await ctx.send(f"❌ {stock_name} 주식 공매도 포지션이 없습니다.")
        return

    current_price = stock_prices.get(stock_name, 0)

    # 공매도 진입 평균 가격 미리 저장
    short_price = data.get("short_price_per_stock", {}).get(stock_name, 0)

    # 손익 계산
    profit_loss = (short_price - current_price) * shorted
    data["money"] += profit_loss

    # 증거금 반환
    refunded_margin = data.get("locked_margin_per_stock", {}).pop(stock_name, 0)
    data["money"] += refunded_margin

    # 공매도 포지션 및 가격 정보 삭제
    data["short_positions"].pop(stock_name, None)
    data.get("short_price_per_stock", {}).pop(stock_name, None)

    # 전체 locked_margin 재계산
    data["locked_margin"] = sum(data.get("locked_margin_per_stock", {}).values())

    await ctx.send(f"✅ {stock_name} 주식 공매도 전량 청산 완료! 손익 {int(profit_loss)}원, 증거금 {int(refunded_margin)}원 반환, 현재 현금 {int(data['money'])}원")

bot.run(TOKEN)
