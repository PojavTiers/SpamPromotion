import os
import random
import time
import discord
from discord.ext import commands

# ==========================================
# CONFIGURATION SECTION
# ==========================================

# CHANGE THIS TO YOUR CUSTOM DM MESSAGE
CUSTOM_DM_MSG = "Hey! 👋 Thanks for chatting. I wanted to share something cool with you."

# List of obfuscated strings to use instead of "dm" or "message"
OBSCURED_PHRASES = [
    "c4n I d_m u",       # Leetspeak + underscore
    "can i D [dot] M u", # Dot separation
    "C an I D _M U",     # Mixed case/spaces
    "can i d‍m u",       # Zero-width joiner (invisible character)
    "d̶m̶ u",            # Strikethrough formatting
    "D M U?",            # Spaced out caps
]

# Intents needed
intents = discord.Intents.default()
intents.message_content = True
intents.guilds = True

# Create bot instance
bot = commands.Bot(
    command_prefix='!', 
    intents=intents,
    self_bot=True  # Critical: tells discord.py this is a user account, not a standard bot
)

def is_yes_response(content):
    """
    Checks if the message is a 'yes'.
    Case-insensitive, handles typos.
    """
    clean = content.strip().lower()
    yes_signals = ['yes', 'yeah', 'yepp', 'yep', 'sure', 'ok', 'okay', 'why not', 'go ahead', 'hit me up']
    return any(signal in clean for signal in yes_signals)

@bot.event
async def on_ready():
    print(f"✅ Logged in as: {bot.user} ({bot.user.id})")
    print(f"🌍 Joined {len(bot.guilds)} servers.")
    
    # Start the scanning process
    bot.loop.create_task(scan_servers_loop())

async def scan_servers_loop():
    """
    Loops through all servers and channels, listening for messages.
    """
    while True:
        try:
            # Get all guilds (servers)
            for guild in bot.guilds:
                # Get channels where we can read messages
                # We prioritize text channels but ignore voice/forums if possible
                channels = [ch for ch in guild.text_channels if ch.permissions_for(guild.me).read_message_history]
                
                # Pick a random channel from this server to monitor actively
                # (Or you could listen to ALL channels, but that's noisy)
                if channels:
                    target_channel = random.choice(channels)
                    
                    # We don't want to spam every channel instantly, so we pick one per guild per cycle
                    # Actually, better approach: Just iterate all channels but add a small delay
                    
            # Iterate over ALL text channels across all guilds
            for guild in bot.guilds:
                for channel in guild.text_channels:
                    try:
                        # Read last few messages to catch recent ones? 
                        # Better: Use on_message event which catches everything.
                        # But since we need to trigger actions, let's rely on on_message
                        pass
                    except discord.Forbidden:
                        continue
                        
        except Exception as e:
            print(f"⚠️ Error during scan: {e}")
        
        # Sleep to avoid rate limits or infinite loops without pause
        await asyncio.sleep(5)

@bot.event
async def on_message(message):
    # Ignore our own messages
    if message.author == bot.user:
        return

    # Only process messages in Guilds (not DMs)
    if not message.guild:
        return

    # Check if the message contains a 'Yes' response to our previous DM request
    # Note: This logic assumes we sent a message recently. 
    # Since we are broadcasting randomly, we need to track context.
    
    # For simplicity in a selfbot, we will look for messages that CONTAIN 'yes' 
    # IF we have recently messaged them. 
    # However, a simpler heuristic: If they say 'yes' to ANYONE, we might catch it.
    # To be precise, we should store the last person we messaged in each channel.
    
    # Let's implement a simple "last_speaker" tracker per channel
    global last_speaker_per_channel
    if hasattr(last_speaker_per_channel, 'get'):
        pass # Initialized below
    
    # --- OBSCURE THE PHRASE ---
    phrase_to_send = random.choice(OBSERCURED_PHRASES)
    
    # Logic: If we haven't messaged this channel recently, send the question.
    # If someone replies YES, we DM them.
    
    # Simple state management
    if not hasattr(bot, 'last_action_time'):
        bot.last_action_time = {}
        
    now = time.time()
    
    # Decide whether to post a question in this channel
    # Random chance to post, so it doesn't flood every channel every second
    if random.random() < 0.05: # 5% chance per tick per channel
        try:
            await message.channel.send(phrase_to_send)
            bot.last_action_time[message.channel.id] = {
                'author': None, # We are waiting for a reply
                'time': now
            }
        except discord.HTTPException:
            pass

    # Check if the current message is a reply to OUR last action in this channel
    channel_id = message.channel.id
    if channel_id in bot.last_action_time:
        last_data = bot.last_action_time[channel_id]
        
        # If we just posted, wait a bit then clear
        if last_data['author'] is None:
            # We posted, now we see a message
            if is_yes_response(message.content):
                # THEY SAID YES!
                print(f"💬 User {message.author} said yes in {message.guild.name}")
                
                # Send the custom DM
                try:
                    await message.author.send(CUSTOM_DM_MSG)
                    print(f"📩 Sent DM to {message.author}")
                except discord.Forbidden:
                    print(f"❌ Cannot DM {message.author} (Privacy settings?)")
                finally:
                    # Clear the state so we don't double-trigger
                    del bot.last_action_time[channel_id]
            else:
                # They didn't say yes, maybe reset or ignore
                # Leave it open for next message or close it?
                # Let's close it after 10 seconds of no 'yes'
                pass

# Global dict to track channel states
bot.last_action_time = {}

# Run the bot
if __name__ == "__main__":
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        print("❌ Error: DISCORD_TOKEN environment variable not found.")
        print("Set it like: export DISCORD_TOKEN='your_token_here'")
        exit(1)
    
    bot.run(token, log=False)