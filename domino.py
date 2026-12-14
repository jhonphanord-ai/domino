# -*- coding: utf-8 -*-
"""
Created on Sun Nov 29 17:59:22 2026

@author: Jhon Wadner Kerson Phanord
"""

import json
import os
import random
import re
import urllib.request
from flask import Flask, jsonify, render_template, request
from flask_socketio import SocketIO, emit, join_room, leave_room

app = Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'domino_sekre_2026')
socketio = SocketIO(app, cors_allowed_origins="*", async_mode=None)

METERED_DOMAIN = os.environ.get('METERED_DOMAIN', 'kersondomino.metered.live')
METERED_SECRET_KEY = os.environ.get('METERED_SECRET_KEY', '')

MIN_PLAYERS = 2
MAX_PLAYERS = 4
WINNING_SCORE = 200

EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")
PHONE_RE = re.compile(r"^\+?[1-9]\d{7,14}$")


def validate_contact(raw_contact):
    cleaned = str(raw_contact or "").strip()
    if EMAIL_RE.match(cleaned):
        return True, "email", cleaned.lower()
    digits = re.sub(r"[\s\-().]", "", cleaned)
    if PHONE_RE.match(digits):
        return True, "phone", digits
    return False, None, ""


def create_room_state(room_key):
    return {
        'room_key': room_key,
        'players': [],            # 2 a 4 jwè aktif nan pati a
        'wait_queue': [],         # Lis atant: moun ki vle jwe pandan yon pati ap dewoule
        'spectators': [],         # Espektatè yo (asiste)
        'board': [],              # Chak eleman: {'tile': [a, b], 'orientation': 'h' | 'v'}
        'left_end': None,
        'right_end': None,
        'turn_index': 0,
        'game_started': False,
        'consecutive_passes': 0,
        'scores': {'teamA': 0, 'teamB': 0},
    }


rooms = {
    'casual': create_room_state('casual'),
    'competition': create_room_state('competition'),
}

# Asosye chak socket id ak sal li ak enfòmasyon li
sid_sessions = {}        # sid -> {'room': 'casual' | 'competition', 'name': ..., 'contact': ..., 'is_competition': bool}
competition_registry = {}  # contact -> {'first_name': ..., 'last_name': ..., 'full_name': ..., 'contact': ..., 'contact_type': ...}


def get_room_key_for_sid(sid):
    sess = sid_sessions.get(sid)
    if sess and sess.get('room') in rooms:
        return sess['room']
    return None


def get_room_for_sid(sid):
    rk = get_room_key_for_sid(sid)
    return (rk, rooms[rk]) if rk else (None, None)


def emit_to_room(room_key, event, data):
    socketio.emit(event, data, room=room_key)


def refresh_sid_mapping(room_key):
    """Asire chak jwè/espektatè/lis atant nan sal la gen bon sid aktyèl nan sid_sessions."""
    room = rooms[room_key]
    for p in room['players']:
        sid_sessions[p['id']] = {
            'room': room_key,
            'name': p['name'],
            'contact': p.get('contact', ''),
            'is_competition': (room_key == 'competition')
        }
        join_room(room_key, sid=p['id'])
    for w in room['wait_queue']:
        sid_sessions[w['id']] = {
            'room': room_key,
            'name': w['name'],
            'contact': w.get('contact', ''),
            'is_competition': (room_key == 'competition')
        }
        join_room(room_key, sid=w['id'])
    for s in room['spectators']:
        sid_sessions[s['id']] = {
            'room': room_key,
            'name': s['name'],
            'contact': s.get('contact', ''),
            'is_competition': (room_key == 'competition')
        }
        join_room(room_key, sid=s['id'])


def create_deck():
    deck = [[i, j] for i in range(7) for j in range(i, 7)]
    random.shuffle(deck)
    return deck


def count_hand_points(hand):
    return sum(tile[0] + tile[1] for tile in hand)


def promote_from_queue(room_key):
    """Mete jwè ki nan lis atant lan anndan pati a lè gen plas epi jwèt la pa ap dewoule."""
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
    room = rooms[room_key]
    turn_idx = room['turn_index']
    started = room['game_started']

    public_state = {
        'room': room_key,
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
            'myTeam': 'A' if idx % 2 == 0 else 'B',
            'queuePosition': None
        }, room=p['id'])

    for idx, w in enumerate(room['wait_queue']):
        socketio.emit('gameState', {
            **public_state,
            'myHand': [],
            'role': 'queued',
            'myTeam': None,
            'queuePosition': idx + 1
        }, room=w['id'])

    for s in room['spectators']:
        socketio.emit('gameState', {
            **public_state,
            'myHand': [],
            'role': 'spectator',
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
    room = rooms[room_key]
    removed_player = None
    for i, p in enumerate(room['players']):
        if p['id'] == sid:
            removed_player = room['players'].pop(i)
            break
    room['wait_queue'] = [w for w in room['wait_queue'] if w['id'] != sid]
    room['spectators'] = [s for s in room['spectators'] if s['id'] != sid]
    return removed_player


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
            {'sender': 'SÈVÈ', 'text': f"{clean_name} ap asiste (gade) jwèt la.", 'isSystem': True}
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
            {'sender': 'SÈVÈ', 'text': f"{clean_name} antre kòm jwè (Ekip {team}).", 'isSystem': True}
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


# ================= SAL RANKONT (REYINYON & PREZANTASYON) =================
meeting_participants = {}  # sid -> {'id': sid, 'name': str, 'is_presenting': bool}
active_presenter_sid = None  # Yon sèl moun ki ka pataje ekran alafwa


def get_active_presenter_sid():
    global active_presenter_sid
    if active_presenter_sid and active_presenter_sid in meeting_participants:
        if meeting_participants[active_presenter_sid].get('is_presenting'):
            return active_presenter_sid
    active_presenter_sid = None
    return None


def broadcast_meeting_state():
    presenter_sid = get_active_presenter_sid()
    plist = list(meeting_participants.values())
    presenter_name = (
        meeting_participants[presenter_sid]['name']
        if presenter_sid and presenter_sid in meeting_participants
        else None
    )
    socketio.emit(
        'meetingState',
        {
            'participants': plist,
            'activePresenterId': presenter_sid,
            'activePresenterName': presenter_name,
        },
        room='meeting',
    )


@socketio.on('join_meeting')
def handle_join_meeting(data):
    sid = request.sid
    data = data or {}
    clean_name = str(data.get('name', '')).strip()[:28] or 'Patisipan'

    prev_sess = sid_sessions.pop(sid, None)
    if prev_sess and prev_sess.get('room') in rooms:
        old_rk = prev_sess['room']
        leave_room(old_rk)
        remove_sid_from_room(old_rk, sid)
        broadcast_state(old_rk)

    join_room('meeting')
    sid_sessions[sid] = {
        'room': 'meeting',
        'name': clean_name,
        'contact': '',
        'is_competition': False
    }
    meeting_participants[sid] = {
        'id': sid,
        'name': clean_name,
        'is_presenting': False
    }

    socketio.emit(
        'meetingChat',
        {'sender': 'SÈVÈ', 'text': f"👋 {clean_name} antre nan Sal Rankont la.", 'isSystem': True},
        room='meeting'
    )
    broadcast_meeting_state()


@socketio.on('meeting_screen_status')
def handle_meeting_screen_status(data):
    global active_presenter_sid
    sid = request.sid
    if sid not in meeting_participants:
        return

    wants_present = bool((data or {}).get('isPresenting'))
    current_presenter = get_active_presenter_sid()
    name = meeting_participants[sid]['name']

    if wants_present:
        if current_presenter and current_presenter != sid:
            other_name = meeting_participants[current_presenter]['name']
            meeting_participants[sid]['is_presenting'] = False
            emit(
                'meetingScreenError',
                {
                    'message': f"⛔ {other_name} deja ap pataje ekran li. Yon sèl moun ka prezante alafwa.",
                    'activePresenterId': current_presenter,
                    'activePresenterName': other_name,
                },
                room=sid,
            )
            broadcast_meeting_state()
            return

        active_presenter_sid = sid
        meeting_participants[sid]['is_presenting'] = True
        socketio.emit(
            'meetingChat',
            {'sender': 'SÈVÈ', 'text': f"🖥️ {name} kòmanse prezante ekran li.", 'isSystem': True},
            room='meeting',
        )
    else:
        meeting_participants[sid]['is_presenting'] = False
        if active_presenter_sid == sid:
            active_presenter_sid = None
        socketio.emit(
            'meetingChat',
            {'sender': 'SÈVÈ', 'text': f"⏹️ {name} sispann prezante ekran li.", 'isSystem': True},
            room='meeting',
        )

    broadcast_meeting_state()


@socketio.on('meeting_chat')
def handle_meeting_chat(data):
    sid = request.sid
    if sid not in meeting_participants:
        return
    text = str((data or {}).get('text', '')).strip()
    if not text:
        return
    sender = meeting_participants[sid]['name']
    socketio.emit('meetingChat', {'sender': sender, 'text': text[:400], 'isSystem': False}, room='meeting')


@socketio.on('meeting_signal')
def handle_meeting_signal(data):
    sid = request.sid
    if sid not in meeting_participants:
        return
    data = data or {}
    target_sid = data.get('to')
    payload = data.get('signal')
    if target_sid in meeting_participants and payload:
        emit('meeting_signal', {'from': sid, 'signal': payload}, room=target_sid)


@socketio.on('join')
def handle_join(data):
    sid = request.sid
    if isinstance(data, dict):
        requested_room = data.get('room', 'casual')
        raw_name = data.get('name', '')
        mode = data.get('mode', 'play')
        is_comp = bool(data.get('isCompetition')) or (requested_room == 'competition')
    else:
        requested_room = 'casual'
        raw_name = data or ''
        mode = 'play'
        is_comp = False

    room_key = 'competition' if (requested_room == 'competition' or is_comp) else 'casual'
    mode = 'spectate' if mode == 'spectate' else 'play'
    contact_norm = ''

    if room_key == 'competition':
        last_name = str((data or {}).get('lastName', '')).strip()
        first_name = str((data or {}).get('firstName', '')).strip()
        raw_contact = (data or {}).get('contact', '')

        if len(last_name) < 2 or len(first_name) < 2:
            emit('errorMsg', {'message': "Non ak prenon obligatwa pou antre nan Sal Konpetisyon an."}, room=sid)
            return

        valid, c_type, c_val = validate_contact(raw_contact)
        if not valid:
            emit('errorMsg', {'message': "Imèl oswa nimewo telefòn konpetisyon an pa valid."}, room=sid)
            return

        contact_norm = c_val
        clean_name = f"{first_name} {last_name}"[:28]

        competition_registry[contact_norm] = {
            'first_name': first_name,
            'last_name': last_name,
            'full_name': f"{first_name} {last_name}",
            'contact': contact_norm,
            'contact_type': c_type,
        }
    else:
        clean_name = str(raw_name).strip()[:15] or 'Envite'

    prev_sess = sid_sessions.get(sid)
    if prev_sess and prev_sess.get('room') in rooms:
        old_room_key = prev_sess['room']
        leave_room(old_room_key)
        was_p = remove_sid_from_room(old_room_key, sid)
        if was_p and rooms[old_room_key]['game_started']:
            rooms[old_room_key]['game_started'] = False
            rooms[old_room_key]['turn_index'] = 0
        broadcast_state(old_room_key)

    join_room(room_key)
    sid_sessions[sid] = {
        'room': room_key,
        'name': clean_name,
        'contact': contact_norm,
        'is_competition': (room_key == 'competition')
    }

    place_user_in_mode(room_key, sid, clean_name, mode, contact=contact_norm)


@socketio.on('switch_role')
def handle_switch_role(data):
    """Pèmèt yon itilizatè ki deja konekte chanje ant Asiste <-> Jwe / Lis atant nan pwòp sal li."""
    sid = request.sid
    room_key, room = get_room_for_sid(sid)
    if not room_key:
        return

    data = data or {}
    target_mode = 'spectate' if data.get('mode') == 'spectate' else 'play'
    sess = sid_sessions.get(sid, {})
    max_len = 28 if room_key == 'competition' else 15
    existing_name = get_name_by_sid(room_key, sid) or str(data.get('name', '')).strip()[:max_len] or 'Envite'
    contact_norm = sess.get('contact', '')

    place_user_in_mode(room_key, sid, existing_name, target_mode, contact=contact_norm)


@socketio.on('start_game')
def handle_start_game(data=None):
    """Pèmèt jwè yo kòmanse pati a avèk 2, 3 oswa 4 jwè nan sal yo."""
    sid = request.sid
    room_key, room = get_room_for_sid(sid)

    if not room_key and isinstance(data, dict):
        req_room = data.get('room')
        if req_room in rooms:
            room_key = req_room
            room = rooms[room_key]

    if not room_key or not room:
        emit('errorMsg', {'message': 'Sal jwèt la pa jwenn. Tanpri re-antre nan sal la.'}, room=sid)
        return

    if room['game_started']:
        return

    if len(room['players']) < MIN_PLAYERS:
        emit('errorMsg', {'message': f'Fòk gen omwen {MIN_PLAYERS} jwè pou kòmanse pati a (kounye a gen {len(room["players"])}).'}, room=sid)
        return

    emit_to_room(
        room_key,
        'chatMessage',
        {
            'sender': 'SÈVÈ',
            'text': f"Pati a kòmanse ak {len(room['players'])} jwè!",
            'isSystem': True
        }
    )
    start_round(room_key)


@socketio.on('play_tile')
def handle_play_tile(data):
    sid = request.sid
    room_key, room = get_room_for_sid(sid)
    if not room_key:
        return

    if not room['game_started'] or len(room['players']) < MIN_PLAYERS:
        return

    player_idx = next((i for i, p in enumerate(room['players']) if p['id'] == sid), None)
    if player_idx is None or player_idx != room['turn_index']:
        emit('errorMsg', {'message': 'Se pa tou pa w pou jwe.'}, room=sid)
        return

    data = data or {}
    tile = data.get('tile')
    side = data.get('side', 'right')

    player = room['players'][player_idx]
    if not any(t == tile or (len(t) == 2 and len(tile) == 2 and t[0] == tile[1] and t[1] == tile[0]) for t in player['hand']):
        emit('errorMsg', {'message': 'Ou pa gen pyès domino sa a nan men w.'}, room=sid)
        return

    if room['left_end'] is not None and room['right_end'] is not None:
        if side not in ('left', 'right') or not is_valid_move(room, tile, side):
            if is_valid_move(room, tile, 'left'):
                side = 'left'
            elif is_valid_move(room, tile, 'right'):
                side = 'right'
            else:
                emit('errorMsg', {'message': 'Kou sa a pa valab sou pwent tab la.'}, room=sid)
                return

    played = remove_tile_from_hand(player['hand'], tile)
    if played is None:
        return

    a, b = played[0], played[1]
    orientation = 'v' if a == b else 'h'

    if room['left_end'] is None or room['right_end'] is None:
        room['left_end'] = a
        room['right_end'] = b
        room['board'].append({'tile': [a, b], 'orientation': orientation})
    elif side == 'left':
        if b == room['left_end']:
            room['left_end'] = a
            room['board'].insert(0, {'tile': [a, b], 'orientation': orientation})
        else:
            room['left_end'] = b
            room['board'].insert(0, {'tile': [b, a], 'orientation': orientation})
    else:
        if a == room['right_end']:
            room['right_end'] = b
            room['board'].append({'tile': [a, b], 'orientation': orientation})
        else:
            room['right_end'] = a
            room['board'].append({'tile': [b, a], 'orientation': orientation})

    room['consecutive_passes'] = 0

    if len(player['hand']) == 0:
        end_round(room_key, winner_index=player_idx)
        return

    room['turn_index'] = (room['turn_index'] + 1) % len(room['players'])
    broadcast_state(room_key)


@socketio.on('pass_turn')
def handle_pass_turn(data=None):
    sid = request.sid
    room_key, room = get_room_for_sid(sid)

    if not room_key and isinstance(data, dict):
        req_room = data.get('room')
        if req_room in rooms:
            room_key = req_room
            room = rooms[room_key]

    if not room_key or not room:
        emit('errorMsg', {'message': 'Sal jwèt la pa jwenn. Tanpri re-antre nan sal la.'}, room=sid)
        return

    if not room['game_started'] or len(room['players']) < MIN_PLAYERS:
        return

    player_idx = next((i for i, p in enumerate(room['players']) if p['id'] == sid), None)
    if player_idx is None:
        return

    if player_idx != room['turn_index']:
        emit('errorMsg', {'message': 'Se pa tou pa w pou pase.'}, room=sid)
        return

    room['consecutive_passes'] += 1
    emit_to_room(
        room_key,
        'chatMessage',
        {'sender': 'SÈVÈ', 'text': f"{room['players'][player_idx]['name']} pase men.", 'isSystem': True}
    )

    if room['consecutive_passes'] >= len(room['players']):
        end_round(room_key, winner_index=None)
        return

    room['turn_index'] = (room['turn_index'] + 1) % len(room['players'])
    broadcast_state(room_key)


@socketio.on('chatMessage')
def handle_chat_message(data):
    sid = request.sid
    room_key, room = get_room_for_sid(sid)
    if not room_key:
        return

    text = ''
    if isinstance(data, str):
        text = data.strip()
    elif isinstance(data, dict):
        text = str(data.get('text', '')).strip()

    if not text:
        return

    sender = get_name_by_sid(room_key, sid) or 'Envite'
    emit_to_room(room_key, 'chatMessage', {'sender': sender, 'text': text[:300], 'isSystem': False})


@socketio.on('disconnect')
def handle_disconnect():
    global active_presenter_sid
    sid = request.sid
    sess = sid_sessions.pop(sid, None)
    if not sess:
        return

    if sid in meeting_participants:
        left_user = meeting_participants.pop(sid)
        if active_presenter_sid == sid:
            active_presenter_sid = None
        socketio.emit(
            'meetingChat',
            {'sender': 'SÈVÈ', 'text': f"🚪 {left_user['name']} kite rankont la.", 'isSystem': True},
            room='meeting'
        )
        broadcast_meeting_state()
        return

    room_key = sess.get('room')
    if room_key not in rooms:
        return

    room = rooms[room_key]
    removed_player = remove_sid_from_room(room_key, sid)
    if removed_player:
        room['game_started'] = False
        room['turn_index'] = 0
        emit_to_room(
            room_key,
            'chatMessage',
            {'sender': 'SÈVÈ', 'text': f"{removed_player['name']} dekonekte. Pati a sispann.", 'isSystem': True}
        )
        promote_from_queue(room_key)
        broadcast_state(room_key)
        return

    broadcast_state(room_key)


@socketio.on("webrtc_signal")
def handle_webrtc_signal(data):
    sid = request.sid
    room_key, room = get_room_for_sid(sid)
    if not room_key:
        return

    data = data or {}
    target_sid = data.get("to")
    payload = data.get("signal")
    if not target_sid or not payload:
        return

    target_sess = sid_sessions.get(target_sid)
    if not target_sess or target_sess.get('room') != room_key:
        return

    emit(
        "webrtc_signal",
        {"from": sid, "signal": payload},
        room=target_sid,
    )


if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    socketio.run(app, host='0.0.0.0', port=port, debug=True)
