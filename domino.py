# -*- coding: utf-8 -*-
"""
Created on Sun Nov 29 17:59:22 2026

@author: Jhon Wadner Kerson Phanord
"""

import json
import os
import random
import re
import secrets
import urllib.request
from flask import Flask, jsonify, render_template, request
from flask_socketio import SocketIO, emit, join_room, leave_room

try:
    from livekit import api as lk_api
    LIVEKIT_SDK_AVAILABLE = True
except ImportError:
    lk_api = None
    LIVEKIT_SDK_AVAILABLE = False

app = Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'domino_sekre_2026')
socketio = SocketIO(app, cors_allowed_origins="*", async_mode=None)

METERED_DOMAIN = os.environ.get('METERED_DOMAIN', 'kersondomino.metered.live')
METERED_SECRET_KEY = os.environ.get('METERED_SECRET_KEY', '')

LIVEKIT_URL = os.environ.get('LIVEKIT_URL', '').strip()
LIVEKIT_API_KEY = os.environ.get('LIVEKIT_API_KEY', '').strip()
LIVEKIT_API_SECRET = os.environ.get('LIVEKIT_API_SECRET', '').strip()

MIN_PLAYERS = 2
MAX_PLAYERS = 4
MAX_PRIVATE_USERS = 10
WINNING_SCORE = 200
MAX_MEETING_CAMERAS = 2  # Moun k ap prezante a + 1 moun ki gen kesyon/sijesyon

EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")
PHONE_RE = re.compile(r"^\+?[1-9]\d{7,14}$")


def is_sfu_configured():
    return bool(LIVEKIT_SDK_AVAILABLE and LIVEKIT_URL and LIVEKIT_API_KEY and LIVEKIT_API_SECRET)


def validate_contact(raw_contact):
    cleaned = str(raw_contact or "").strip()
    if EMAIL_RE.match(cleaned):
        return True, "email", cleaned.lower()
    digits = re.sub(r"[\s\-().]", "", cleaned)
    if PHONE_RE.match(digits):
        return True, "phone", digits
    return False, None, ""


def is_private_room_key(room_key):
    return isinstance(room_key, str) and "__priv__" in room_key


def get_base_room_type(room_key):
    if not isinstance(room_key, str):
        return 'casual'
    return room_key.split('__priv__')[0]


def generate_private_code():
    while True:
        code = secrets.token_hex(3).upper()  # eg. "A3F91C"
        if not any(k.endswith(f"__priv__{code}") for k in rooms) and not any(k.endswith(f"__priv__{code}") for k in meeting_rooms):
            return code


def create_room_state(room_key, max_users=None):
    return {
        'room_key': room_key,
        'base_type': get_base_room_type(room_key),
        'is_private': is_private_room_key(room_key),
        'max_users': max_users,
        'players': [],            # 2 a 4 jwè aktif nan pati a (P2P)
        'wait_queue': [],         # Lis atant (SFU)
        'spectators': [],         # Espektatè yo (SFU)
        'board': [],
        'left_end': None,
        'right_end': None,
        'turn_index': 0,
        'game_started': False,
        'consecutive_passes': 0,
        'scores': {'teamA': 0, 'teamB': 0},
    }


def create_meeting_room_state(room_key, max_users=None):
    return {
        'room_key': room_key,
        'is_private': is_private_room_key(room_key),
        'max_users': max_users,
        'participants': {},       # sid -> {'id', 'name', 'is_presenting', 'camera_open', 'mic_muted', 'role_slot'}
        'active_presenter_sid': None,
        'active_camera_order': [],
    }


rooms = {
    'casual': create_room_state('casual', max_users=None),
    'competition': create_room_state('competition', max_users=None),
}

meeting_rooms = {
    'meeting': create_meeting_room_state('meeting', max_users=None),
}

sid_sessions = {}
competition_registry = {}
sfu_publishers = {}


def count_room_users(room):
    return len(room['players']) + len(room['wait_queue']) + len(room['spectators'])


def user_already_in_room(room, sid):
    return (
        any(p['id'] == sid for p in room['players'])
        or any(w['id'] == sid for w in room['wait_queue'])
        or any(s['id'] == sid for s in room['spectators'])
    )


def ensure_game_room(room_key):
    if room_key not in rooms:
        base = get_base_room_type(room_key)
        if base in ('casual', 'competition') and is_private_room_key(room_key):
            rooms[room_key] = create_room_state(room_key, max_users=MAX_PRIVATE_USERS)
    return rooms.get(room_key)


def ensure_meeting_room(room_key):
    if room_key not in meeting_rooms:
        if room_key == 'meeting' or (room_key.startswith('meeting__priv__')):
            max_u = MAX_PRIVATE_USERS if is_private_room_key(room_key) else None
            meeting_rooms[room_key] = create_meeting_room_state(room_key, max_users=max_u)
    return meeting_rooms.get(room_key)


def is_active_player(room_key, sid):
    room = rooms.get(room_key)
    if not room:
        return False
    return any(p['id'] == sid for p in room['players'])


def get_room_key_for_sid(sid):
    sess = sid_sessions.get(sid)
    if sess and sess.get('room') in rooms:
        return sess['room']
    return None


def get_room_for_sid(sid):
    rk = get_room_key_for_sid(sid)
    return (rk, rooms[rk]) if rk else (None, None)


def get_meeting_room_for_sid(sid):
    sess = sid_sessions.get(sid)
    if sess and sess.get('room') in meeting_rooms:
        rk = sess['room']
        return rk, meeting_rooms[rk]
    for rk, mr in meeting_rooms.items():
        if sid in mr['participants']:
            return rk, mr
    return None, None


def emit_to_room(room_key, event, data):
    socketio.emit(event, data, room=room_key)


def refresh_sid_mapping(room_key):
    room = rooms[room_key]
    is_comp = (room['base_type'] == 'competition')
    for p in room['players']:
        sid_sessions[p['id']] = {
            'room': room_key,
            'name': p['name'],
            'contact': p.get('contact', ''),
            'is_competition': is_comp
        }
        join_room(room_key, sid=p['id'])
    for w in room['wait_queue']:
        sid_sessions[w['id']] = {
            'room': room_key,
            'name': w['name'],
            'contact': w.get('contact', ''),
            'is_competition': is_comp
        }
        join_room(room_key, sid=w['id'])
    for s in room['spectators']:
        sid_sessions[s['id']] = {
            'room': room_key,
            'name': s['name'],
            'contact': s.get('contact', ''),
            'is_competition': is_comp
        }
        join_room(room_key, sid=s['id'])


def create_deck():
    deck = [[i, j] for i in range(7) for j in range(i, 7)]
    random.shuffle(deck)
    return deck


def count_hand_points(hand):
    return sum(tile[0] + tile[1] for tile in hand)


def promote_from_queue(room_key):
    room = rooms[room_key]
    if room['game_started']:
        return

    while len(room['players']) < MAX_PLAYERS and room['wait_queue']:
        next_waiting = room['wait_queue'].pop(0)
        if not any(p['id'] == next_waiting['id'] for p in room['players']):
            room['players'].append({
                'id': next_waiting['id'],
                'name': next_waiting['name'],
                'contact': next_waiting.get('contact', ''),
                'hand': []
            })
            emit_to_room(
                room_key,
                'chatMessage',
                {
                    'sender': 'SÈVÈ',
                    'text': f"{next_waiting['name']} sot nan lis atant lan epi antre kòm jwè.",
                    'isSystem': True
                }
            )


def start_round(room_key, starter_index=None):
    room = rooms[room_key]
    promote_from_queue(room_key)

    unique_players = []
    seen_ids = set()
    for p in room['players']:
        if p['id'] not in seen_ids:
            seen_ids.add(p['id'])
            unique_players.append(p)
    room['players'] = unique_players[:MAX_PLAYERS]

    if len(room['players']) < MIN_PLAYERS:
        room['game_started'] = False
        room['board'] = []
        room['left_end'] = None
        room['right_end'] = None
        room['turn_index'] = 0
        broadcast_state(room_key)
        return

    deck = create_deck()
    room['board'] = []
    room['left_end'] = None
    room['right_end'] = None
    room['consecutive_passes'] = 0
    room['game_started'] = True
    room['turn_index'] = 0

    for idx, player in enumerate(room['players']):
        player['hand'] = [list(t) for t in deck[idx * 7 : (idx + 1) * 7]]
        if starter_index is None and ([6, 6] in player['hand'] or [6, 6] in [sorted(x) for x in player['hand']]):
            room['turn_index'] = idx

    if starter_index is not None:
        room['turn_index'] = starter_index % len(room['players'])

    refresh_sid_mapping(room_key)
    broadcast_state(room_key)


def end_round(room_key, winner_index=None):
    room = rooms[room_key]
    room['game_started'] = False

    if len(room['players']) < MIN_PLAYERS:
        broadcast_state(room_key)
        return

    team_a_pts = sum(
        count_hand_points(p['hand']) for idx, p in enumerate(room['players']) if idx % 2 == 0
    )
    team_b_pts = sum(
        count_hand_points(p['hand']) for idx, p in enumerate(room['players']) if idx % 2 == 1
    )
    next_starter = 0

    if winner_index is not None:
        is_team_a = (winner_index % 2 == 0)
        pts_won = team_b_pts if is_team_a else team_a_pts
        if is_team_a:
            room['scores']['teamA'] += pts_won
        else:
            room['scores']['teamB'] += pts_won
        msg = f"{room['players'][winner_index]['name']} fini domino li! Ekip {'A' if is_team_a else 'B'} pran {pts_won} pwen."
        next_starter = winner_index
    else:
        if team_a_pts < team_b_pts:
            room['scores']['teamA'] += team_b_pts
            msg = f"Jwèt la fèmen! Ekip A ({team_a_pts}) bat Ekip B ({team_b_pts}) epi pran {team_b_pts} pwen."
            next_starter = 0
        elif team_b_pts < team_a_pts:
            room['scores']['teamB'] += team_a_pts
            msg = f"Jwèt la fèmen! Ekip B ({team_b_pts}) bat Ekip A ({team_a_pts}) epi pran {team_a_pts} pwen."
            next_starter = 1 if len(room['players']) > 1 else 0
        else:
            msg = f"Jwèt la fèmen ak egalite ({team_a_pts} pwen)! Pèsonn pa pran pwen."

    emit_to_room(room_key, 'chatMessage', {'sender': 'SÈVÈ', 'text': msg, 'isSystem': True})

    if room['scores']['teamA'] >= WINNING_SCORE or room['scores']['teamB'] >= WINNING_SCORE:
        champ = "Ekip A" if room['scores']['teamA'] >= WINNING_SCORE else "Ekip B"
        emit_to_room(room_key, 'gameOver', f"🏆 {champ} GENYEN PATI A!")
        room['scores'] = {'teamA': 0, 'teamB': 0}
        broadcast_state(room_key)
        socketio.sleep(4)
        if len(room['players']) + len(room['wait_queue']) >= MIN_PLAYERS:
            start_round(room_key, 0)
        else:
            promote_from_queue(room_key)
            broadcast_state(room_key)
    else:
        broadcast_state(room_key)
        socketio.sleep(4)
        if len(room['players']) + len(room['wait_queue']) >= MIN_PLAYERS:
            start_round(room_key, next_starter)
        else:
            promote_from_queue(room_key)
            broadcast_state(room_key)


def broadcast_state(room_key):
    room = rooms.get(room_key)
    if not room:
        return
    turn_idx = room['turn_index']
    started = room['game_started']
    active_p2p_ids = [p['id'] for p in room['players']]

    public_state = {
        'room': room_key,
        'baseType': room['base_type'],
        'isPrivate': room['is_private'],
        'maxUsers': room['max_users'],
        'totalUsers': count_room_users(room),
        'board': room['board'],
        'leftEnd': room['left_end'],
        'rightEnd': room['right_end'],
        'gameStarted': started,
        'playerCount': len(room['players']),
        'minPlayers': MIN_PLAYERS,
        'maxPlayers': MAX_PLAYERS,
        'canStart': (not started) and (MIN_PLAYERS <= len(room['players']) <= MAX_PLAYERS),
        'scores': room['scores'],
        'currentTurn': room['players'][turn_idx]['name'] if room['players'] and started and turn_idx < len(room['players']) else None,
        'p2pPeerIds': active_p2p_ids,
        'sfuEnabled': is_sfu_configured(),
        'playersInfo': [
            {
                'id': p['id'],
                'name': p['name'],
                'team': 'A' if idx % 2 == 0 else 'B',
                'count': len(p['hand']),
                'isTurn': idx == turn_idx and started
            }
            for idx, p in enumerate(room['players'])
        ],
        'queueInfo': [
            {
                'id': w['id'],
                'name': w['name'],
                'position': idx + 1
            }
            for idx, w in enumerate(room['wait_queue'])
        ],
        'spectatorCount': len(room['spectators'])
    }

    for idx, p in enumerate(room['players']):
        socketio.emit('gameState', {
            **public_state,
            'myHand': p['hand'],
            'role': 'player',
            'mediaMode': 'p2p',
            'myTeam': 'A' if idx % 2 == 0 else 'B',
            'queuePosition': None
        }, room=p['id'])

    for idx, w in enumerate(room['wait_queue']):
        socketio.emit('gameState', {
            **public_state,
            'myHand': [],
            'role': 'queued',
            'mediaMode': 'sfu',
            'myTeam': None,
            'queuePosition': idx + 1
        }, room=w['id'])

    for s in room['spectators']:
        socketio.emit('gameState', {
            **public_state,
            'myHand': [],
            'role': 'spectator',
            'mediaMode': 'sfu',
            'myTeam': None,
            'queuePosition': None
        }, room=s['id'])


def is_valid_move(room, tile, side):
    if not isinstance(tile, list) or len(tile) != 2:
        return False
    a, b = tile[0], tile[1]
    l_end = room['left_end']
    r_end = room['right_end']
    if l_end is None or r_end is None:
        return True
    if side == 'left':
        return a == l_end or b == l_end
    if side == 'right':
        return a == r_end or b == r_end
    return False


def remove_tile_from_hand(hand, tile):
    for i, t in enumerate(hand):
        if t == tile or (t[0] == tile[1] and t[1] == tile[0]):
            return hand.pop(i)
    return None


@app.route('/')
def index():
    return render_template('index.html')


@app.route('/sfu-token', methods=['POST'])
def sfu_token():
    """Jenere yon LiveKit SFU Token: jwè (2-4) pibliye 1 kopi; espektatè (asistan) resevwa sèlman."""
    if not is_sfu_configured():
        return jsonify({
            "configured": False,
            "error": "LiveKit SFU poko konfigire sou sèvè a (LIVEKIT_URL / LIVEKIT_API_KEY / LIVEKIT_API_SECRET)."
        }), 503

    data = request.get_json(silent=True) or {}
    sid = str(data.get('sid', '')).strip()
    room_key = str(data.get('room', 'casual')).strip()
    if room_key not in rooms:
        room_key = 'casual'

    sess = sid_sessions.get(sid)
    if not sess:
        return jsonify({"configured": True, "error": "Sesyon pa jwenn."}), 403

    player_active = is_active_player(room_key, sid)
    display_name = sess.get('name') or 'Patisipan'
    lk_room_name = f"kersondomino_{room_key}"

    grant = lk_api.VideoGrants(
        room_join=True,
        room=lk_room_name,
        can_publish=player_active,
        can_subscribe=True,
        can_publish_data=False,
    )

    token = (
        lk_api.AccessToken(LIVEKIT_API_KEY, LIVEKIT_API_SECRET)
        .with_identity(sid)
        .with_name(display_name)
        .with_grants(grant)
        .to_jwt()
    )

    return jsonify({
        "configured": True,
        "url": LIVEKIT_URL,
        "token": token,
        "roomName": lk_room_name,
        "canPublish": player_active,
    })


@app.route('/turn-config')
def turn_config():
    ice_servers = [
        {"urls": "stun:stun.l.google.com:19302"},
        {"urls": "stun:stun1.l.google.com:19302"}
    ]
    if METERED_DOMAIN and METERED_SECRET_KEY:
        try:
            url = f"https://{METERED_DOMAIN}/api/v1/turn/credential?secretKey={METERED_SECRET_KEY}"
            req = urllib.request.Request(
                url,
                data=json.dumps({"expiryInSeconds": 3600}).encode('utf-8'),
                headers={"Content-Type": "application/json"},
                method="POST"
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                cred = json.loads(resp.read().decode('utf-8'))
                username = cred.get("username")
                password = cred.get("password")
                if username and password:
                    ice_servers.extend([
                        {"urls": "stun:stun.relay.metered.ca:80"},
                        {
                            "urls": "turn:global.relay.metered.ca:80",
                            "username": username,
                            "credential": password
                        },
                        {
                            "urls": "turn:global.relay.metered.ca:80?transport=tcp",
                            "username": username,
                            "credential": password
                        },
                        {
                            "urls": "turn:global.relay.metered.ca:443",
                            "username": username,
                            "credential": password
                        },
                        {
                            "urls": "turns:global.relay.metered.ca:443?transport=tcp",
                            "username": username,
                            "credential": password
                        }
                    ])
        except Exception as e:
            print("Erè rekiperasyon Metered TURN:", e)

    return jsonify({"iceServers": ice_servers})


def get_name_by_sid(room_key, sid):
    room = rooms[room_key]
    for p in room['players']:
        if p['id'] == sid:
            return p['name']
    for w in room['wait_queue']:
        if w['id'] == sid:
            return w['name']
    for s in room['spectators']:
        if s['id'] == sid:
            return s['name']
    sess = sid_sessions.get(sid)
    return sess['name'] if sess else None


def remove_sid_from_room(room_key, sid):
    room = rooms.get(room_key)
    if not room:
        return None
    removed_player = None
    for i, p in enumerate(room['players']):
        if p['id'] == sid:
            removed_player = room['players'].pop(i)
            break
    room['wait_queue'] = [w for w in room['wait_queue'] if w['id'] != sid]
    room['spectators'] = [s for s in room['spectators'] if s['id'] != sid]
    sfu_publishers.pop((room_key, sid), None)
    return removed_player


def cleanup_empty_private_room(room_key):
    if not is_private_room_key(room_key):
        return
    if room_key in rooms and count_room_users(rooms[room_key]) == 0:
        rooms.pop(room_key, None)
    if room_key in meeting_rooms and len(meeting_rooms[room_key]['participants']) == 0:
        meeting_rooms.pop(room_key, None)


def leave_any_previous_room(sid, new_room_key=None):
    prev_sess = sid_sessions.get(sid)
    if not prev_sess:
        return
    old_rk = prev_sess.get('room')
    if not old_rk or old_rk == new_room_key:
        return

    if old_rk in rooms:
        leave_room(old_rk)
        removed = remove_sid_from_room(old_rk, sid)
        if removed and rooms[old_rk]['game_started']:
            rooms[old_rk]['game_started'] = False
            rooms[old_rk]['turn_index'] = 0
        if old_rk in rooms:
            broadcast_state(old_rk)
            cleanup_empty_private_room(old_rk)

    if old_rk in meeting_rooms:
        mr = meeting_rooms[old_rk]
        if sid in mr['participants']:
            p = mr['participants'].pop(sid)
            if mr['active_presenter_sid'] == sid:
                mr['active_presenter_sid'] = None
            if sid in mr['active_camera_order']:
                mr['active_camera_order'].remove(sid)
            leave_room(old_rk)
            socketio.emit(
                'meetingChat',
                {'sender': 'SÈVÈ', 'text': f"👋 {p['name']} kite sal rankont lan.", 'isSystem': True},
                room=old_rk,
            )
            broadcast_meeting_state(old_rk)
            cleanup_empty_private_room(old_rk)


def place_user_in_mode(room_key, sid, clean_name, mode, contact=''):
    room = rooms[room_key]
    was_active_player = any(p['id'] == sid for p in room['players'])
    remove_sid_from_room(room_key, sid)

    if was_active_player and room['game_started']:
        room['game_started'] = False
        room['turn_index'] = 0
        emit_to_room(
            room_key,
            'chatMessage',
            {'sender': 'SÈVÈ', 'text': f"{clean_name} kite tab la. Pati a sispann.", 'isSystem': True}
        )

    if mode == 'spectate':
        room['spectators'].append({'id': sid, 'name': clean_name, 'contact': contact})
        emit_to_room(
            room_key,
            'chatMessage',
            {'sender': 'SÈVÈ', 'text': f"{clean_name} ap asiste jwèt la (mòd SFU).", 'isSystem': True}
        )
        promote_from_queue(room_key)
        broadcast_state(room_key)
        return

    if not room['game_started'] and len(room['players']) < MAX_PLAYERS:
        room['players'].append({'id': sid, 'name': clean_name, 'contact': contact, 'hand': []})
        team = 'A' if (len(room['players']) - 1) % 2 == 0 else 'B'
        emit_to_room(
            room_key,
            'chatMessage',
            {'sender': 'SÈVÈ', 'text': f"{clean_name} antre kòm jwè (Ekip {team}, P2P).", 'isSystem': True}
        )
        if len(room['players']) == MAX_PLAYERS:
            start_round(room_key)
        else:
            broadcast_state(room_key)
    else:
        room['wait_queue'].append({'id': sid, 'name': clean_name, 'contact': contact})
        pos = len(room['wait_queue'])
        emit(
            'errorMsg',
            {
                'message': f"Yon pati deja ap dewoule oswa tab la plen. Ou nan lis atant lan (#{pos}) pou pwochen pati a."
            },
            room=sid
        )
        emit_to_room(
            room_key,
            'chatMessage',
            {
                'sender': 'SÈVÈ',
                'text': f"{clean_name} mete tèt li nan lis atant lan (#{pos}).",
                'isSystem': True
            }
        )
        broadcast_state(room_key)


# ================= KREYASYON SAL PRIVE (MAKSIMÒM 10 MOUN) =================
@socketio.on('create_private_room')
def handle_create_private_room(data):
    sid = request.sid
    data = data or {}
    base_type = str(data.get('baseType', 'casual')).strip()
    if base_type not in ('casual', 'competition', 'meeting'):
        base_type = 'casual'

    code = generate_private_code()
    room_key = f"{base_type}__priv__{code}"

    if base_type == 'meeting':
        meeting_rooms[room_key] = create_meeting_room_state(room_key, max_users=MAX_PRIVATE_USERS)
    else:
        rooms[room_key] = create_room_state(room_key, max_users=MAX_PRIVATE_USERS)

    emit(
        'privateRoomCreated',
        {
            'roomKey': room_key,
            'baseType': base_type,
            'code': code,
            'maxUsers': MAX_PRIVATE_USERS,
        },
        room=sid,
    )


# ================= EVÈNMAN JWÈT DOMINO (SAL LIB, KONPETISYON, & SAL PRIVE) =================
@socketio.on('join')
def handle_join(data):
    sid = request.sid
    data = data or {}

    requested_room = str(data.get('room', '')).strip()
    if requested_room and is_private_room_key(requested_room):
        base_type = get_base_room_type(requested_room)
        if base_type not in ('casual', 'competition'):
            base_type = 'competition' if data.get('isCompetition') else 'casual'
            room_key = base_type
        else:
            room_key = requested_room
        is_comp = (base_type == 'competition')
        room = ensure_game_room(room_key)
    else:
        is_comp = bool(data.get('isCompetition')) or requested_room == 'competition'
        room_key = 'competition' if is_comp else 'casual'
        room = rooms[room_key]

    if room['max_users'] and not user_already_in_room(room, sid) and count_room_users(room) >= room['max_users']:
        emit(
            'errorMsg',
            {'message': f"⛔ Sal prive sa a plen! Maksimòm {room['max_users']} moun ka antre ladan l."},
            room=sid
        )
        return

    mode = data.get('mode') if data.get('mode') in ('play', 'spectate') else 'play'
    contact = ''

    if is_comp:
        first_name = str(data.get('firstName', '')).strip()[:20]
        last_name = str(data.get('lastName', '')).strip()[:20]
        raw_contact = str(data.get('contact', '')).strip()

        if len(first_name) < 2 or len(last_name) < 2:
            emit('errorMsg', {'message': "Tanpri antre non ak prenon valid pou konpetisyon an."}, room=sid)
            return

        ok, ctype, normalized_contact = validate_contact(raw_contact)
        if not ok:
            emit('errorMsg', {'message': "Imèl oswa nimewo telefòn lan pa valid."}, room=sid)
            return

        clean_name = f"{first_name} {last_name}"
        contact = normalized_contact
        competition_registry[sid] = {
            'firstName': first_name,
            'lastName': last_name,
            'fullName': clean_name,
            'contact': contact,
            'contactType': ctype,
        }
    else:
        raw_name = str(data.get('name', '')).strip()[:25]
        clean_name = raw_name if raw_name else f"Jwè_{sid[:4]}"

    leave_any_previous_room(sid, new_room_key=room_key)

    join_room(room_key)
    sid_sessions[sid] = {
        'room': room_key,
        'name': clean_name,
        'contact': contact,
        'is_competition': is_comp,
    }
    place_user_in_mode(room_key, sid, clean_name, mode, contact)


@socketio.on('switch_role')
def handle_switch_role(data):
    sid = request.sid
    data = data or {}
    rk, room = get_room_for_sid(sid)
    if not rk:
        requested = str(data.get('room', '')).strip()
        if requested and is_private_room_key(requested):
            rk = requested
            room = ensure_game_room(rk)
        else:
            rk = 'competition' if (requested == 'competition' or data.get('isCompetition')) else 'casual'
            room = rooms[rk]
        join_room(rk)

    if not room:
        return

    mode = data.get('mode') if data.get('mode') in ('play', 'spectate') else 'spectate'
    sess = sid_sessions.get(sid, {})
    clean_name = get_name_by_sid(rk, sid) or str(data.get('name', '')).strip()[:25] or f"Jwè_{sid[:4]}"
    contact = sess.get('contact') or str(data.get('contact', '')).strip()

    sid_sessions[sid] = {
        'room': rk,
        'name': clean_name,
        'contact': contact,
        'is_competition': (room['base_type'] == 'competition'),
    }
    place_user_in_mode(rk, sid, clean_name, mode, contact)


@socketio.on('start_game')
def handle_start_game(data=None):
    sid = request.sid
    rk, room = get_room_for_sid(sid)
    if not rk or room['game_started']:
        return
    if not is_active_player(rk, sid):
        return
    if MIN_PLAYERS <= len(room['players']) <= MAX_PLAYERS:
        emit_to_room(
            rk,
            'chatMessage',
            {'sender': 'SÈVÈ', 'text': f"Pati a kòmanse ak {len(room['players'])} jwè!", 'isSystem': True}
        )
        start_round(rk)


@socketio.on('play_tile')
def handle_play_tile(data):
    sid = request.sid
    rk, room = get_room_for_sid(sid)
    if not rk or not room['game_started']:
        return

    data = data or {}
    players = room['players']
    turn_idx = room['turn_index']
    if not players or turn_idx >= len(players):
        return

    current_player = players[turn_idx]
    if current_player['id'] != sid:
        emit('errorMsg', {'message': "Se pa tou pa w!"}, room=sid)
        return

    tile = data.get('tile')
    side = data.get('side', 'left')
    if side not in ('left', 'right'):
        side = 'left'

    if not isinstance(tile, list) or len(tile) != 2:
        return

    if not any(t == tile or (t[0] == tile[1] and t[1] == tile[0]) for t in current_player['hand']):
        emit('errorMsg', {'message': "Ou pa gen domino sa a nan men w."}, room=sid)
        return

    if not is_valid_move(room, tile, side):
        emit('errorMsg', {'message': "Domino sa a pa ka ale sou bò sa a."}, room=sid)
        return

    played = remove_tile_from_hand(current_player['hand'], tile)
    if not played:
        return

    a, b = played[0], played[1]
    if room['left_end'] is None or room['right_end'] is None:
        room['board'] = [[a, b]]
        room['left_end'] = a
        room['right_end'] = b
    elif side == 'left':
        l_end = room['left_end']
        oriented = [a, b] if b == l_end else [b, a]
        room['board'].insert(0, oriented)
        room['left_end'] = oriented[0]
    else:
        r_end = room['right_end']
        oriented = [a, b] if a == r_end else [b, a]
        room['board'].append(oriented)
        room['right_end'] = oriented[1]

    room['consecutive_passes'] = 0

    if len(current_player['hand']) == 0:
        end_round(rk, winner_index=turn_idx)
        return

    room['turn_index'] = (turn_idx + 1) % len(players)
    broadcast_state(rk)


@socketio.on('pass_turn')
def handle_pass_turn(data=None):
    sid = request.sid
    rk, room = get_room_for_sid(sid)
    if not rk or not room['game_started']:
        return

    players = room['players']
    turn_idx = room['turn_index']
    if not players or turn_idx >= len(players):
        return

    current_player = players[turn_idx]
    if current_player['id'] != sid:
        emit('errorMsg', {'message': "Se pa tou pa w pou w pase!"}, room=sid)
        return

    if room['left_end'] is not None and room['right_end'] is not None:
        has_playable = any(
            is_valid_move(room, t, 'left') or is_valid_move(room, t, 'right')
            for t in current_player['hand']
        )
        if has_playable:
            emit('errorMsg', {'message': "Ou gen yon domino ki ka jwe! Ou pa ka pase."}, room=sid)
            return

    room['consecutive_passes'] += 1
    emit_to_room(
        rk,
        'chatMessage',
        {'sender': 'SÈVÈ', 'text': f"⏭️ {current_player['name']} pase tou li.", 'isSystem': True}
    )

    if room['consecutive_passes'] >= len(players):
        end_round(rk, winner_index=None)
        return

    room['turn_index'] = (turn_idx + 1) % len(players)
    broadcast_state(rk)


@socketio.on('chatMessage')
def handle_game_chat(data):
    sid = request.sid
    rk, _ = get_room_for_sid(sid)
    if not rk:
        return
    text = str((data or {}).get('text', '')).strip()
    if not text:
        return
    sender = get_name_by_sid(rk, sid) or 'Patisipan'
    emit_to_room(rk, 'chatMessage', {'sender': sender, 'text': text[:400], 'isSystem': False})


@socketio.on('webrtc_signal')
def handle_webrtc_signal(data):
    sid = request.sid
    rk, _ = get_room_for_sid(sid)
    if not rk or not is_active_player(rk, sid):
        return
    data = data or {}
    target_sid = data.get('to')
    payload = data.get('signal')
    if target_sid and is_active_player(rk, target_sid) and payload:
        emit('webrtc_signal', {'from': sid, 'signal': payload}, room=target_sid)


# ================= SAL RANKONT (GRAN SAL & SAL PRIVE MAKSIMÒM 10 MOUN) =================
def cleanup_meeting_camera_state(mr):
    valid_order = []
    for s in mr['active_camera_order']:
        if s in mr['participants'] and mr['participants'][s].get('camera_open'):
            if s not in valid_order:
                valid_order.append(s)
    mr['active_camera_order'] = valid_order[:MAX_MEETING_CAMERAS]

    ap = mr['active_presenter_sid']
    if ap and (ap not in mr['participants'] or not mr['participants'][ap].get('is_presenting')):
        mr['active_presenter_sid'] = None

    for sid_key, p in mr['participants'].items():
        if not p.get('camera_open'):
            p['role_slot'] = None
        elif sid_key == mr['active_presenter_sid']:
            p['role_slot'] = 'presenter'
        else:
            p['role_slot'] = 'questioner'


def broadcast_meeting_state(room_key):
    mr = meeting_rooms.get(room_key)
    if not mr:
        return
    cleanup_meeting_camera_state(mr)
    presenter_sid = mr['active_presenter_sid']
    plist = list(mr['participants'].values())
    presenter_name = (
        mr['participants'][presenter_sid]['name']
        if presenter_sid and presenter_sid in mr['participants']
        else None
    )
    socketio.emit(
        'meetingState',
        {
            'room': room_key,
            'isPrivate': mr['is_private'],
            'maxUsers': mr['max_users'],
            'participants': plist,
            'activePresenterId': presenter_sid,
            'activePresenterName': presenter_name,
            'activeCameraIds': list(mr['active_camera_order']),
            'maxCameras': MAX_MEETING_CAMERAS,
        },
        room=room_key,
    )


@socketio.on('join_meeting')
def handle_join_meeting(data):
    sid = request.sid
    data = data or {}
    clean_name = str(data.get('name', '')).strip()[:28] or 'Patisipan'
    requested_room = str(data.get('room', 'meeting')).strip()

    if requested_room and requested_room.startswith('meeting__priv__'):
        room_key = requested_room
    else:
        room_key = 'meeting'

    mr = ensure_meeting_room(room_key)
    if not mr:
        return

    if mr['max_users'] and sid not in mr['participants'] and len(mr['participants']) >= mr['max_users']:
        emit(
            'errorMsg',
            {'message': f"⛔ Sal rankont prive sa a plen! Maksimòm {mr['max_users']} moun ka antre ladan l."},
            room=sid
        )
        return

    leave_any_previous_room(sid, new_room_key=room_key)

    join_room(room_key)
    sid_sessions[sid] = {
        'room': room_key,
        'name': clean_name,
        'contact': '',
        'is_competition': False
    }
    mr['participants'][sid] = {
        'id': sid,
        'name': clean_name,
        'is_presenting': False,
        'camera_open': False,
        'mic_muted': False,
        'role_slot': None,
    }

    socketio.emit(
        'meetingChat',
        {'sender': 'SÈVÈ', 'text': f"👋 {clean_name} antre nan {'Sal Rankont Prive a' if mr['is_private'] else 'Sal Rankont la'}.", 'isSystem': True},
        room=room_key
    )
    broadcast_meeting_state(room_key)


@socketio.on('meeting_camera_status')
def handle_meeting_camera_status(data):
    sid = request.sid
    room_key, mr = get_meeting_room_for_sid(sid)
    if not mr or sid not in mr['participants']:
        return

    cleanup_meeting_camera_state(mr)
    wants_cam = bool((data or {}).get('cameraOpen'))
    name = mr['participants'][sid]['name']

    if wants_cam:
        if sid in mr['active_camera_order']:
            mr['participants'][sid]['camera_open'] = True
            broadcast_meeting_state(room_key)
            return

        if len(mr['active_camera_order']) >= MAX_MEETING_CAMERAS:
            emit(
                'meetingCameraError',
                {
                    'message': "⛔ Gen 2 kamera deja ouvè (prezantatè a ak 1 patisipan). Fèmen yon kamera anvan w ouvri pa w la.",
                    'activeCameraIds': list(mr['active_camera_order']),
                },
                room=sid,
            )
            emit('meetingCameraAllowed', {'allowed': False, 'cameraOpen': False}, room=sid)
            broadcast_meeting_state(room_key)
            return

        mr['active_camera_order'].append(sid)
        mr['participants'][sid]['camera_open'] = True
        cleanup_meeting_camera_state(mr)
        emit('meetingCameraAllowed', {'allowed': True, 'cameraOpen': True}, room=sid)
        slot_label = "Prezantatè" if mr['participants'][sid]['role_slot'] == 'presenter' else "Kesyon / Sijesyon"
        socketio.emit(
            'meetingChat',
            {'sender': 'SÈVÈ', 'text': f"🎥 {name} ouvri kamera li ({slot_label}).", 'isSystem': True},
            room=room_key,
        )
    else:
        mr['participants'][sid]['camera_open'] = False
        if sid in mr['active_camera_order']:
            mr['active_camera_order'].remove(sid)
        cleanup_meeting_camera_state(mr)
        emit('meetingCameraAllowed', {'allowed': True, 'cameraOpen': False}, room=sid)
        socketio.emit(
            'meetingChat',
            {'sender': 'SÈVÈ', 'text': f"📷 {name} fèmen kamera li.", 'isSystem': True},
            room=room_key,
        )

    broadcast_meeting_state(room_key)


@socketio.on('meeting_screen_status')
def handle_meeting_screen_status(data):
    sid = request.sid
    room_key, mr = get_meeting_room_for_sid(sid)
    if not mr or sid not in mr['participants']:
        return

    cleanup_meeting_camera_state(mr)
    wants_present = bool((data or {}).get('isPresenting'))
    current_presenter = mr['active_presenter_sid']
    name = mr['participants'][sid]['name']

    if wants_present:
        if current_presenter and current_presenter != sid:
            other_name = mr['participants'][current_presenter]['name']
            mr['participants'][sid]['is_presenting'] = False
            emit(
                'meetingScreenError',
                {
                    'message': f"⛔ {other_name} deja ap pataje ekran li. Yon sèl moun ka prezante alafwa.",
                    'activePresenterId': current_presenter,
                    'activePresenterName': other_name,
                },
                room=sid,
            )
            broadcast_meeting_state(room_key)
            return

        if sid not in mr['active_camera_order'] and len(mr['active_camera_order']) >= MAX_MEETING_CAMERAS:
            removed_sid = mr['active_camera_order'].pop()
            if removed_sid in mr['participants']:
                mr['participants'][removed_sid]['camera_open'] = False
                mr['participants'][removed_sid]['role_slot'] = None
                emit(
                    'meetingCameraForcedOff',
                    {'message': "ℹ️ Kamera w fèmen otomatikman pou bay prezantatè a plas."},
                    room=removed_sid,
                )

        if sid not in mr['active_camera_order']:
            mr['active_camera_order'].insert(0, sid)
        mr['participants'][sid]['camera_open'] = True
        mr['active_presenter_sid'] = sid
        mr['participants'][sid]['is_presenting'] = True
        cleanup_meeting_camera_state(mr)

        socketio.emit(
            'meetingChat',
            {'sender': 'SÈVÈ', 'text': f"🖥️ {name} kòmanse prezante ekran li.", 'isSystem': True},
            room=room_key,
        )
    else:
        mr['participants'][sid]['is_presenting'] = False
        if mr['active_presenter_sid'] == sid:
            mr['active_presenter_sid'] = None
        cleanup_meeting_camera_state(mr)
        socketio.emit(
            'meetingChat',
            {'sender': 'SÈVÈ', 'text': f"⏹️ {name} sispann prezante ekran li.", 'isSystem': True},
            room=room_key,
        )

    broadcast_meeting_state(room_key)


@socketio.on('meeting_moderator_control')
def handle_meeting_moderator_control(data):
    sid = request.sid
    room_key, mr = get_meeting_room_for_sid(sid)
    if not mr or sid not in mr['participants'] or mr['active_presenter_sid'] != sid:
        emit('errorMsg', {'message': "Se moun k ap prezante a sèlman ki ka fèmen kamera oswa mikwo lòt patisipan."}, room=sid)
        return

    data = data or {}
    target_sid = data.get('targetId')
    action = data.get('action')

    if not target_sid or target_sid not in mr['participants'] or target_sid == sid:
        return

    target_name = mr['participants'][target_sid]['name']
    presenter_name = mr['participants'][sid]['name']
    close_cam = action in ('close_camera', 'close_both')
    mute_mic = action in ('mute_mic', 'close_both')

    if close_cam:
        mr['participants'][target_sid]['camera_open'] = False
        mr['participants'][target_sid]['role_slot'] = None
        if target_sid in mr['active_camera_order']:
            mr['active_camera_order'].remove(target_sid)

    if mute_mic:
        mr['participants'][target_sid]['mic_muted'] = True

    cleanup_meeting_camera_state(mr)

    emit(
        'meetingHostControlApplied',
        {
            'byName': presenter_name,
            'closeCamera': close_cam,
            'muteMic': mute_mic,
            'message': f"ℹ️ {presenter_name} fèmen {'kamera w ak mikwo w' if (close_cam and mute_mic) else ('kamera w' if close_cam else 'mikwo w')} pou bay yon lòt moun plas."
        },
        room=target_sid,
    )

    detail = "kamera l ak mikwo l" if (close_cam and mute_mic) else ("kamera l" if close_cam else "mikwo l")
    socketio.emit(
        'meetingChat',
        {'sender': 'SÈVÈ', 'text': f"🎛️ {presenter_name} fèmen {detail} {target_name}.", 'isSystem': True},
        room=room_key,
    )
    broadcast_meeting_state(room_key)


@socketio.on('meeting_chat')
def handle_meeting_chat(data):
    sid = request.sid
    room_key, mr = get_meeting_room_for_sid(sid)
    if not mr or sid not in mr['participants']:
        return
    text = str((data or {}).get('text', '')).strip()
    if not text:
        return
    sender = mr['participants'][sid]['name']
    socketio.emit('meetingChat', {'sender': sender, 'text': text[:400], 'isSystem': False}, room=room_key)


@socketio.on('meeting_signal')
def handle_meeting_signal(data):
    sid = request.sid
    room_key, mr = get_meeting_room_for_sid(sid)
    if not mr or sid not in mr['participants']:
        return
    data = data or {}
    target_sid = data.get('to')
    payload = data.get('signal')
    if target_sid in mr['participants'] and payload:
        emit('meeting_signal', {'from': sid, 'signal': payload}, room=target_sid)


@socketio.on('disconnect')
def handle_disconnect():
    sid = request.sid
    sess = sid_sessions.pop(sid, None)
    competition_registry.pop(sid, None)

    for rk in list(meeting_rooms.keys()):
        mr = meeting_rooms[rk]
        if sid in mr['participants']:
            p = mr['participants'].pop(sid)
            if mr['active_presenter_sid'] == sid:
                mr['active_presenter_sid'] = None
            if sid in mr['active_camera_order']:
                mr['active_camera_order'].remove(sid)
            socketio.emit(
                'meetingChat',
                {'sender': 'SÈVÈ', 'text': f"👋 {p['name']} kite sal rankont la.", 'isSystem': True},
                room=rk,
            )
            broadcast_meeting_state(rk)
            cleanup_empty_private_room(rk)

    if sess and sess.get('room') in rooms:
        rk = sess['room']
        room = rooms[rk]
        removed = remove_sid_from_room(rk, sid)
        if removed:
            if room['game_started']:
                room['game_started'] = False
                room['turn_index'] = 0
            emit_to_room(
                rk,
                'chatMessage',
                {'sender': 'SÈVÈ', 'text': f"{removed['name']} dekonekte.", 'isSystem': True}
            )
            promote_from_queue(rk)
        broadcast_state(rk)
        cleanup_empty_private_room(rk)


if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    socketio.run(app, host='0.0.0.0', port=port, debug=True, allow_unsafe_werkzeug=True)
