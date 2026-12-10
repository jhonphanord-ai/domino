# -*- coding: utf-8 -*-
"""
Created on Sun Nov 29 17:59:22 2026

@author: Jhon Wadner Kerson Phanord
"""

import json
import os
import random
import urllib.request
from flask import Flask, jsonify, render_template, request
from flask_socketio import SocketIO, emit

app = Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'domino_sekre_2026')
socketio = SocketIO(app, cors_allowed_origins="*", async_mode=None)

METERED_DOMAIN = os.environ.get('METERED_DOMAIN', 'kersondomino.metered.live')
METERED_SECRET_KEY = os.environ.get('METERED_SECRET_KEY', '')

MIN_PLAYERS = 2
MAX_PLAYERS = 4

players = []      # 2 a 4 jwè aktif nan pati a
wait_queue = []   # Lis atant: moun ki vle jwe pandan yon pati ap dewoule
spectators = []   # Espektatè yo (asiste)
board = []        # Chak eleman: {'tile': [a, b], 'orientation': 'h' | 'v'}
left_end = None
right_end = None
turn_index = 0
game_started = False
consecutive_passes = 0
scores = {'teamA': 0, 'teamB': 0}
WINNING_SCORE = 200


def create_deck():
    deck = [[i, j] for i in range(7) for j in range(i, 7)]
    random.shuffle(deck)
    return deck


def count_hand_points(hand):
    return sum(tile[0] + tile[1] for tile in hand)


def promote_from_queue():
    """Mete jwè ki nan lis atant lan anndan pati a lè gen plas epi jwèt la pa ap dewoule."""
    global players, wait_queue
    if game_started:
        return

    while len(players) < MAX_PLAYERS and wait_queue:
        next_waiting = wait_queue.pop(0)
        if not any(p['id'] == next_waiting['id'] for p in players):
            players.append({
                'id': next_waiting['id'],
                'name': next_waiting['name'],
                'hand': []
            })
            socketio.emit(
                'chatMessage',
                {
                    'sender': 'SÈVÈ',
                    'text': f"{next_waiting['name']} sot nan lis atant lan epi antre kòm jwè.",
                    'isSystem': True
                }
            )


def start_round(starter_index=None):
    global board, left_end, right_end, turn_index, game_started, consecutive_passes

    promote_from_queue()

    if len(players) < MIN_PLAYERS:
        game_started = False
        board = []
        left_end = None
        right_end = None
        turn_index = 0
        broadcast_state()
        return

    deck = create_deck()
    board = []
    left_end = None
    right_end = None
    consecutive_passes = 0
    game_started = True
    turn_index = 0

    for idx, player in enumerate(players):
        player['hand'] = deck[idx * 7 : (idx + 1) * 7]
        if starter_index is None and [6, 6] in player['hand']:
            turn_index = idx

    if starter_index is not None:
        turn_index = starter_index % len(players)

    broadcast_state()


def end_round(winner_index=None):
    global game_started, scores
    game_started = False

    if len(players) < MIN_PLAYERS:
        broadcast_state()
        return

    team_a_pts = sum(
        count_hand_points(p['hand']) for idx, p in enumerate(players) if idx % 2 == 0
    )
    team_b_pts = sum(
        count_hand_points(p['hand']) for idx, p in enumerate(players) if idx % 2 == 1
    )
    next_starter = 0

    if winner_index is not None:
        is_team_a = (winner_index % 2 == 0)
        pts_won = team_b_pts if is_team_a else team_a_pts
        if is_team_a:
            scores['teamA'] += pts_won
        else:
            scores['teamB'] += pts_won
        msg = f"{players[winner_index]['name']} fini domino li! Ekip {'A' if is_team_a else 'B'} pran {pts_won} pwen."
        next_starter = winner_index
    else:
        if team_a_pts < team_b_pts:
            scores['teamA'] += team_b_pts
            msg = f"Jwèt la fèmen! Ekip A ({team_a_pts}) bat Ekip B ({team_b_pts}) epi pran {team_b_pts} pwen."
            next_starter = 0
        elif team_b_pts < team_a_pts:
            scores['teamB'] += team_a_pts
            msg = f"Jwèt la fèmen! Ekip B ({team_b_pts}) bat Ekip A ({team_a_pts}) epi pran {team_a_pts} pwen."
            next_starter = 1 if len(players) > 1 else 0
        else:
            msg = f"Jwèt la fèmen ak egalite ({team_a_pts} pwen)! Pèsonn pa pran pwen."

    socketio.emit('chatMessage', {'sender': 'SÈVÈ', 'text': msg, 'isSystem': True})

    if scores['teamA'] >= WINNING_SCORE or scores['teamB'] >= WINNING_SCORE:
        champ = "Ekip A" if scores['teamA'] >= WINNING_SCORE else "Ekip B"
        socketio.emit('gameOver', f"🏆 {champ} GENYEN PATI A!")
        scores = {'teamA': 0, 'teamB': 0}
        broadcast_state()
        socketio.sleep(4)
        if len(players) + len(wait_queue) >= MIN_PLAYERS:
            start_round(0)
        else:
            promote_from_queue()
            broadcast_state()
    else:
        broadcast_state()
        socketio.sleep(4)
        if len(players) + len(wait_queue) >= MIN_PLAYERS:
            start_round(next_starter)
        else:
            promote_from_queue()
            broadcast_state()


def broadcast_state():
    public_state = {
        'board': board,
        'leftEnd': left_end,
        'rightEnd': right_end,
        'gameStarted': game_started,
        'playerCount': len(players),
        'minPlayers': MIN_PLAYERS,
        'maxPlayers': MAX_PLAYERS,
        'canStart': (not game_started) and (MIN_PLAYERS <= len(players) <= MAX_PLAYERS),
        'scores': scores,
        'currentTurn': players[turn_index]['name'] if players and game_started and turn_index < len(players) else None,
        'playersInfo': [
            {
                'id': p['id'],
                'name': p['name'],
                'team': 'A' if idx % 2 == 0 else 'B',
                'count': len(p['hand']),
                'isTurn': idx == turn_index and game_started
            }
            for idx, p in enumerate(players)
        ],
        'queueInfo': [
            {
                'id': w['id'],
                'name': w['name'],
                'position': idx + 1
            }
            for idx, w in enumerate(wait_queue)
        ],
        'spectatorCount': len(spectators)
    }

    for idx, p in enumerate(players):
        socketio.emit('gameState', {
            **public_state,
            'myHand': p['hand'],
            'role': 'player',
            'myTeam': 'A' if idx % 2 == 0 else 'B',
            'queuePosition': None
        }, room=p['id'])

    for idx, w in enumerate(wait_queue):
        socketio.emit('gameState', {
            **public_state,
            'myHand': [],
            'role': 'queued',
            'myTeam': None,
            'queuePosition': idx + 1
        }, room=w['id'])

    for s in spectators:
        socketio.emit('gameState', {
            **public_state,
            'myHand': [],
            'role': 'spectator',
            'myTeam': None,
            'queuePosition': None
        }, room=s['id'])


def is_valid_move(tile, side):
    if not isinstance(tile, list) or len(tile) != 2:
        return False
    a, b = tile[0], tile[1]
    if left_end is None or right_end is None:
        return True
    if side == 'left':
        return a == left_end or b == left_end
    if side == 'right':
        return a == right_end or b == right_end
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


def get_name_by_sid(sid):
    for p in players:
        if p['id'] == sid:
            return p['name']
    for w in wait_queue:
        if w['id'] == sid:
            return w['name']
    for s in spectators:
        if s['id'] == sid:
            return s['name']
    return None


def remove_sid_everywhere(sid):
    global players, wait_queue, spectators
    removed_player = None
    for i, p in enumerate(players):
        if p['id'] == sid:
            removed_player = players.pop(i)
            break
    wait_queue = [w for w in wait_queue if w['id'] != sid]
    spectators = [s for s in spectators if s['id'] != sid]
    return removed_player


def place_user_in_mode(sid, clean_name, mode):
    global game_started, turn_index

    was_active_player = any(p['id'] == sid for p in players)
    remove_sid_everywhere(sid)

    if was_active_player and game_started:
        game_started = False
        turn_index = 0
        socketio.emit(
            'chatMessage',
            {'sender': 'SÈVÈ', 'text': f"{clean_name} kite tab la. Pati a sispann.", 'isSystem': True}
        )

    if mode == 'spectate':
        spectators.append({'id': sid, 'name': clean_name})
        socketio.emit(
            'chatMessage',
            {'sender': 'SÈVÈ', 'text': f"{clean_name} ap asiste (gade) jwèt la.", 'isSystem': True}
        )
        promote_from_queue()
        broadcast_state()
        return

    # Mòd 'play': si pati a poko kòmanse epi gen mwens pase 4 jwè, li antre dirèkteman
    if not game_started and len(players) < MAX_PLAYERS:
        players.append({'id': sid, 'name': clean_name, 'hand': []})
        team = 'A' if (len(players) - 1) % 2 == 0 else 'B'
        socketio.emit(
            'chatMessage',
            {'sender': 'SÈVÈ', 'text': f"{clean_name} antre kòm jwè (Ekip {team}).", 'isSystem': True}
        )
        if len(players) == MAX_PLAYERS:
            start_round()
        else:
            broadcast_state()
    else:
        wait_queue.append({'id': sid, 'name': clean_name})
        pos = len(wait_queue)
        emit(
            'errorMsg',
            {
                'message': f"Yon pati deja ap dewoule oswa tab la plen. Ou nan lis atant lan (#{pos}) pou pwochen pati a."
            },
            room=sid
        )
        socketio.emit(
            'chatMessage',
            {
                'sender': 'SÈVÈ',
                'text': f"{clean_name} mete tèt li nan lis atant lan (#{pos}).",
                'isSystem': True
            }
        )
        broadcast_state()


@socketio.on('join')
def handle_join(data):
    sid = request.sid
    if isinstance(data, dict):
        raw_name = data.get('name', '')
        mode = data.get('mode', 'play')
    else:
        raw_name = data or ''
        mode = 'play'

    clean_name = str(raw_name).strip()[:15] or 'Envite'
    mode = 'spectate' if mode == 'spectate' else 'play'
    place_user_in_mode(sid, clean_name, mode)


@socketio.on('switch_role')
def handle_switch_role(data):
    """Pèmèt yon itilizatè ki deja konekte chanje ant Asiste <-> Jwe / Lis atant san rafrechi paj la."""
    sid = request.sid
    data = data or {}
    target_mode = 'spectate' if data.get('mode') == 'spectate' else 'play'
    existing_name = get_name_by_sid(sid) or str(data.get('name', '')).strip()[:15] or 'Envite'
    place_user_in_mode(sid, existing_name, target_mode)


@socketio.on('start_game')
def handle_start_game():
    """Pèmèt jwè yo kòmanse pati a avèk 2, 3 oswa 4 jwè."""
    global game_started
    if game_started:
        return
    if len(players) < MIN_PLAYERS:
        emit('errorMsg', {'message': 'Fòk gen omwen 2 jwè pou kòmanse pati a.'}, room=request.sid)
        return

    socketio.emit(
        'chatMessage',
        {
            'sender': 'SÈVÈ',
            'text': f"Pati a kòmanse ak {len(players)} jwè!",
            'isSystem': True
        }
    )
    start_round()


@socketio.on('play_tile')
def handle_play_tile(data):
    global board, left_end, right_end, turn_index, consecutive_passes
    sid = request.sid

    if not game_started or len(players) < MIN_PLAYERS:
        return

    player_idx = next((i for i, p in enumerate(players) if p['id'] == sid), None)
    if player_idx is None or player_idx != turn_index:
        emit('errorMsg', {'message': 'Se pa tou pa w pou jwe.'}, room=sid)
        return

    data = data or {}
    tile = data.get('tile')
    side = data.get('side', 'right')

    player = players[player_idx]
    if not any(t == tile or (len(t) == 2 and len(tile) == 2 and t[0] == tile[1] and t[1] == tile[0]) for t in player['hand']):
        emit('errorMsg', {'message': 'Ou pa gen pyès domino sa a nan men w.'}, room=sid)
        return

    if left_end is not None and right_end is not None:
        if side not in ('left', 'right') or not is_valid_move(tile, side):
            if is_valid_move(tile, 'left'):
                side = 'left'
            elif is_valid_move(tile, 'right'):
                side = 'right'
            else:
                emit('errorMsg', {'message': 'Kou sa a pa valab sou pwent tab la.'}, room=sid)
                return

    played = remove_tile_from_hand(player['hand'], tile)
    if played is None:
        return

    a, b = played[0], played[1]
    orientation = 'v' if a == b else 'h'

    if left_end is None or right_end is None:
        left_end = a
        right_end = b
        board.append({'tile': [a, b], 'orientation': orientation})
    elif side == 'left':
        if b == left_end:
            left_end = a
            board.insert(0, {'tile': [a, b], 'orientation': orientation})
        else:
            left_end = b
            board.insert(0, {'tile': [b, a], 'orientation': orientation})
    else:
        if a == right_end:
            right_end = b
            board.append({'tile': [a, b], 'orientation': orientation})
        else:
            right_end = a
            board.append({'tile': [b, a], 'orientation': orientation})

    consecutive_passes = 0

    if len(player['hand']) == 0:
        end_round(winner_index=player_idx)
        return

    turn_index = (turn_index + 1) % len(players)
    broadcast_state()


@socketio.on('pass_turn')
def handle_pass_turn():
    global turn_index, consecutive_passes
    sid = request.sid

    if not game_started or len(players) < MIN_PLAYERS:
        return

    player_idx = next((i for i, p in enumerate(players) if p['id'] == sid), None)
    if player_idx is None or player_idx != turn_index:
        return

    consecutive_passes += 1
    socketio.emit(
        'chatMessage',
        {'sender': 'SÈVÈ', 'text': f"{players[player_idx]['name']} pase men.", 'isSystem': True}
    )

    if consecutive_passes >= len(players):
        end_round(winner_index=None)
        return

    turn_index = (turn_index + 1) % len(players)
    broadcast_state()


@socketio.on('chatMessage')
def handle_chat_message(data):
    sid = request.sid
    text = ''
    if isinstance(data, str):
        text = data.strip()
    elif isinstance(data, dict):
        text = str(data.get('text', '')).strip()

    if not text:
        return

    sender = get_name_by_sid(sid) or 'Envite'
    socketio.emit('chatMessage', {'sender': sender, 'text': text[:300], 'isSystem': False})


@socketio.on('disconnect')
def handle_disconnect():
    global game_started, turn_index
    sid = request.sid

    removed_player = remove_sid_everywhere(sid)
    if removed_player:
        game_started = False
        turn_index = 0
        socketio.emit(
            'chatMessage',
            {'sender': 'SÈVÈ', 'text': f"{removed_player['name']} dekonekte. Pati a sispann.", 'isSystem': True}
        )
        promote_from_queue()
        broadcast_state()
        return

    broadcast_state()


@socketio.on("webrtc_signal")
def handle_webrtc_signal(data):
    data = data or {}
    target_sid = data.get("to")
    payload = data.get("signal")
    if target_sid and payload:
        emit(
            "webrtc_signal",
            {"from": request.sid, "signal": payload},
            room=target_sid,
        )


if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    socketio.run(app, host='0.0.0.0', port=port, debug=True)
