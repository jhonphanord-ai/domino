# -*- coding: utf-8 -*-
"""
Created on Sun Nov 29 17:59:22 2026

@author: Jhon Wadner Kerson Phanord
"""

import os
import random
from flask import Flask, render_template, request
from flask_socketio import SocketIO, emit

app = Flask(__name__)
app.config['SECRET_KEY'] = 'domino_sekre_2026'
socketio = SocketIO(app, cors_allowed_origins="*")

players = []      # Maksimòm 4 jwè (0 & 2 = Ekip A | 1 & 3 = Ekip B)
spectators = []   # Espektatè yo
board = []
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

def start_round(starter_index=None):
    global board, left_end, right_end, turn_index, game_started, consecutive_passes
    deck = create_deck()
    board = []
    left_end = None
    right_end = None
    consecutive_passes = 0
    game_started = True

    for idx, player in enumerate(players):
        player['hand'] = deck[idx * 7 : (idx + 1) * 7]
        if starter_index is None and [6, 6] in player['hand']:
            turn_index = idx

    if starter_index is not None:
        turn_index = starter_index

    broadcast_state()

def end_round(winner_index=None):
    global game_started, scores
    game_started = False
    team_a_pts = count_hand_points(players[0]['hand']) + count_hand_points(players[2]['hand'])
    team_b_pts = count_hand_points(players[1]['hand']) + count_hand_points(players[3]['hand'])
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
            next_starter = 1
        else:
            msg = f"Jwèt la fèmen ak egalite ({team_a_pts} pwen)! Pèsonn pa pran pwen."

    socketio.emit('chatMessage', {'sender': 'SÈVÈ', 'text': msg, 'isSystem': True})

    if scores['teamA'] >= WINNING_SCORE or scores['teamB'] >= WINNING_SCORE:
        champ = f"Ekip A ({players[0]['name']} & {players[2]['name']})" if scores['teamA'] >= WINNING_SCORE else f"Ekip B ({players[1]['name']} & {players[3]['name']})"
        socketio.emit('gameOver', f"🏆 {champ} GENYEN PATI A!")
        scores = {'teamA': 0, 'teamB': 0}
        socketio.sleep(4)
        if len(players) == 4:
            start_round(0)
    else:
        broadcast_state()
        socketio.sleep(4)
        if len(players) == 4:
            start_round(next_starter)

def broadcast_state():
    public_state = {
        'board': board,
        'leftEnd': left_end,
        'rightEnd': right_end,
        'gameStarted': game_started,
        'scores': scores,
        'currentTurn': players[turn_index]['name'] if players and turn_index < len(players) else None,
        'playersInfo': [
            {
                'name': p['name'],
                'team': 'A' if idx % 2 == 0 else 'B',
                'count': len(p['hand']),
                'isTurn': idx == turn_index
            }
            for idx, p in enumerate(players)
        ],
        'spectatorCount': len(spectators)
    }

    for idx, p in enumerate(players):
        socketio.emit('gameState', {
            **public_state,
            'myHand': p['hand'],
            'role': 'player',
            'myTeam': 'A' if idx % 2 == 0 else 'B'
        }, room=p['id'])

    for s in spectators:
        socketio.emit('gameState', {
            **public_state,
            'myHand': [],
            'role': 'spectator'
        }, room=s['id'])

@app.route('/')
def index():
    return render_template('index.html')

@socketio.on('join')
def handle_join(player_name):
    clean_name = (player_name or 'Envite').strip()[:15]
    sid = request.sid

    if len(players) < 4 and not game_started:
        players.append({'id': sid, 'name': clean_name, 'hand': []})
        team = 'A' if (len(players) - 1) % 2 == 0 else 'B'
        emit('chatMessage', {'sender': 'SÈVÈ', 'text': f"{clean_name} antre nan Ekip {team}.", 'isSystem': True}, broadcast=True)
        if len(players) == 4:
            start_round()
        else:
            broadcast_state()
    else:
        spectators.append({'id': sid, 'name': clean_name})
        emit('chatMessage', {'sender': 'SÈVÈ', 'text': f"{clean_name} ap gade jwèt la.", 'isSystem': True}, broadcast=True)
        broadcast_state()

@socketio.on('playTile')
def handle_play_tile(data):
    global left_end, right_end, turn_index, consecutive_passes
    sid = request.sid
    player_idx = next((i for i, p in enumerate(players) if p['id'] == sid), -1)

    if player_idx != turn_index or not game_started:
        return

    player = players[player_idx]
    tile_index = data['tileIndex']
    side = data['side']
    if tile_index >= len(player['hand']):
        return

    tile = player['hand'][tile_index]
    valid = False

    if len(board) == 0:
        board.append(tile)
        left_end, right_end = tile[0], tile[1]
        valid = True
    elif side == 'left':
        if tile[1] == left_end:
            board.insert(0, tile)
            left_end = tile[0]
            valid = True
        elif tile[0] == left_end:
            board.insert(0, [tile[1], tile[0]])
            left_end = tile[1]
            valid = True
    elif side == 'right':
        if tile[0] == right_end:
            board.append(tile)
            right_end = tile[1]
            valid = True
        elif tile[1] == right_end:
            board.append([tile[1], tile[0]])
            right_end = tile[0]
            valid = True

    if valid:
        consecutive_passes = 0
        player['hand'].pop(tile_index)
        if len(player['hand']) == 0:
            end_round(player_idx)
        else:
            turn_index = (turn_index + 1) % 4
            broadcast_state()

@socketio.on('passTurn')
def handle_pass_turn():
    global turn_index, consecutive_passes
    sid = request.sid
    player_idx = next((i for i, p in enumerate(players) if p['id'] == sid), -1)

    if player_idx == turn_index and game_started:
        consecutive_passes += 1
        emit('chatMessage', {'sender': 'SÈVÈ', 'text': f"{players[player_idx]['name']} pase!", 'isSystem': True}, broadcast=True)
        if consecutive_passes >= 4:
            end_round(None)
        else:
            turn_index = (turn_index + 1) % 4
            broadcast_state()

@socketio.on('sendChat')
def handle_chat(msg):
    sid = request.sid
    user = next((p['name'] for p in players if p['id'] == sid), None)
    if not user:
        user = next((s['name'] for s in spectators if s['id'] == sid), 'Envite')
    if msg and msg.strip():
        emit('chatMessage', {'sender': user, 'text': msg.strip()[:150], 'isSystem': False}, broadcast=True)

@socketio.on('disconnect')
def handle_disconnect():
    global players, spectators, game_started
    sid = request.sid
    players = [p for p in players if p['id'] != sid]
    spectators = [s for s in spectators if s['id'] != sid]
    if len(players) < 4 and game_started:
        game_started = False
        emit('chatMessage', {'sender': 'SÈVÈ', 'text': 'Yon jwè dekonekte. Jwèt la kanpe.', 'isSystem': True}, broadcast=True)
    broadcast_state()

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    print(f"Sèvè Domino Python lan demare sou http://localhost:{port}")
    socketio.run(app, host='0.0.0.0', port=port, allow_unsafe_werkzeug=True)
