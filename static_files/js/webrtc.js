// WebRTC Mesh Manager for Academy LMS Classroom
// Supports camera, mic, screen sharing, receive-only peers, ICE candidate queueing, and renegotiation.
class WebRTCMeshManager {
    constructor(sendSignalCallback, onRemoteStreamAdded, onRemoteStreamRemoved) {
        this.sendSignal = sendSignalCallback;
        this.onRemoteStreamAdded = onRemoteStreamAdded;
        this.onRemoteStreamRemoved = onRemoteStreamRemoved;
        this.peers = {}; // peerChannel -> { connection, meta, stream, pendingCandidates }
        this.localStream = null;
        this.localAudioTrack = null;
        this.localVideoTrack = null;
        this.screenTrack = null;
        this.screenStream = null;

        this.iceConfig = {
            iceServers: [
                { urls: 'stun:stun.l.google.com:19302' },
                { urls: 'stun:stun1.l.google.com:19302' }
            ]
        };
    }

    setLocalStream(stream) {
        this.localStream = stream || null;
        this.localAudioTrack = stream && stream.getAudioTracks().length ? stream.getAudioTracks()[0] : null;
        this.localVideoTrack = stream && stream.getVideoTracks().length ? stream.getVideoTracks()[0] : null;
    }

    getActiveVideoTrack() {
        return this.screenTrack || this.localVideoTrack || null;
    }

    getActiveVideoStream() {
        return this.screenStream || this.localStream || null;
    }

    async addPeer(peerChannel, peerMeta, isInitiator) {
        if (this.peers[peerChannel]) {
            if (peerMeta) this.peers[peerChannel].meta = peerMeta;
            return this.peers[peerChannel];
        }

        const pc = new RTCPeerConnection(this.iceConfig);
        const peerObj = {
            connection: pc,
            meta: peerMeta || { username: 'Participant', full_name: 'Participant', role: 'student' },
            stream: new MediaStream(),
            pendingCandidates: []
        };
        this.peers[peerChannel] = peerObj;

        // Attach audio transceiver (sendrecv if we have audio, else recvonly so we still hear remote audio)
        if (this.localAudioTrack) {
            pc.addTrack(this.localAudioTrack, this.localStream || new MediaStream([this.localAudioTrack]));
        } else {
            pc.addTransceiver('audio', { direction: 'recvonly' });
        }

        // Attach video transceiver (screen share takes priority over camera; else recvonly so we still see trainer!)
        const activeVideo = this.getActiveVideoTrack();
        if (activeVideo) {
            pc.addTrack(activeVideo, this.getActiveVideoStream() || new MediaStream([activeVideo]));
        } else {
            pc.addTransceiver('video', { direction: 'recvonly' });
        }

        pc.onicecandidate = (e) => {
            if (e.candidate) {
                this.sendSignal(peerChannel, { ice: e.candidate });
            }
        };

        pc.ontrack = (e) => {
            if (e.streams && e.streams[0]) {
                e.streams[0].getTracks().forEach((t) => {
                    if (!peerObj.stream.getTracks().includes(t)) {
                        peerObj.stream.addTrack(t);
                    }
                });
            } else if (e.track && !peerObj.stream.getTracks().includes(e.track)) {
                peerObj.stream.addTrack(e.track);
            }
            if (this.onRemoteStreamAdded) {
                this.onRemoteStreamAdded(peerChannel, peerObj.meta, peerObj.stream);
            }
        };

        pc.onconnectionstatechange = () => {
            if (pc.connectionState === 'failed' || pc.connectionState === 'closed') {
                this.removePeer(peerChannel);
            }
        };

        if (isInitiator) {
            await this._createAndSendOffer(peerChannel, pc);
        }

        return peerObj;
    }

    async _createAndSendOffer(peerChannel, pc) {
        try {
            const offer = await pc.createOffer();
            await pc.setLocalDescription(offer);
            this.sendSignal(peerChannel, { sdp: pc.localDescription });
        } catch (err) {
            console.error('RTC offer error:', err);
        }
    }

    async handleSignalingData(senderChannel, senderMeta, data) {
        let peerObj = this.peers[senderChannel];
        if (!peerObj) {
            peerObj = await this.addPeer(senderChannel, senderMeta, false);
        } else if (senderMeta) {
            peerObj.meta = Object.assign({}, peerObj.meta, senderMeta);
        }

        const pc = peerObj.connection;

        try {
            if (data.sdp) {
                const desc = new RTCSessionDescription(data.sdp);

                // Avoid glare if both sides sent offers simultaneously
                if (desc.type === 'offer' && pc.signalingState !== 'stable') {
                    await pc.setLocalDescription({ type: 'rollback' });
                }

                await pc.setRemoteDescription(desc);

                // Flush queued ICE candidates now that remoteDescription is set
                while (peerObj.pendingCandidates.length) {
                    const candidate = peerObj.pendingCandidates.shift();
                    try {
                        await pc.addIceCandidate(new RTCIceCandidate(candidate));
                    } catch (iceErr) {
                        console.warn('Queued ICE error:', iceErr);
                    }
                }

                if (desc.type === 'offer') {
                    const answer = await pc.createAnswer();
                    await pc.setLocalDescription(answer);
                    this.sendSignal(senderChannel, { sdp: pc.localDescription });
                }
            } else if (data.ice) {
                if (pc.remoteDescription && pc.remoteDescription.type) {
                    await pc.addIceCandidate(new RTCIceCandidate(data.ice));
                } else {
                    peerObj.pendingCandidates.push(data.ice);
                }
            }
        } catch (err) {
            console.error('Signaling handling error:', err);
        }
    }

    async setScreenShareTrack(screenTrack, screenStream) {
        this.screenTrack = screenTrack || null;
        this.screenStream = screenStream || null;
        await this.replaceVideoTrack(this.getActiveVideoTrack());
    }

    async replaceVideoTrack(newTrack) {
        const entries = Object.entries(this.peers);
        for (const [peerChannel, peerObj] of entries) {
            const pc = peerObj.connection;
            const transceiver = pc.getTransceivers().find(
                (t) => (t.sender && t.sender.track && t.sender.track.kind === 'video') ||
                       (t.receiver && t.receiver.track && t.receiver.track.kind === 'video')
            );
            if (!transceiver) continue;

            const needsRenegotiation = Boolean(newTrack) && transceiver.direction === 'recvonly';
            if (needsRenegotiation) {
                transceiver.direction = 'sendrecv';
            }
            try {
                await transceiver.sender.replaceTrack(newTrack || null);
                if (needsRenegotiation) {
                    await this._createAndSendOffer(peerChannel, pc);
                }
            } catch (err) {
                console.error('replaceVideoTrack error:', err);
            }
        }
    }

    async replaceAudioTrack(newTrack) {
        this.localAudioTrack = newTrack || null;
        const entries = Object.entries(this.peers);
        for (const [peerChannel, peerObj] of entries) {
            const pc = peerObj.connection;
            const transceiver = pc.getTransceivers().find(
                (t) => (t.sender && t.sender.track && t.sender.track.kind === 'audio') ||
                       (t.receiver && t.receiver.track && t.receiver.track.kind === 'audio')
            );
            if (!transceiver) continue;

            const needsRenegotiation = Boolean(newTrack) && transceiver.direction === 'recvonly';
            if (needsRenegotiation) {
                transceiver.direction = 'sendrecv';
            }
            try {
                await transceiver.sender.replaceTrack(newTrack || null);
                if (needsRenegotiation) {
                    await this._createAndSendOffer(peerChannel, pc);
                }
            } catch (err) {
                console.error('replaceAudioTrack error:', err);
            }
        }
    }

    getRemoteStream(peerChannel) {
        return this.peers[peerChannel] ? this.peers[peerChannel].stream : null;
    }

    toggleMic(enabled) {
        if (this.localAudioTrack) this.localAudioTrack.enabled = enabled;
        if (this.localStream) this.localStream.getAudioTracks().forEach((t) => (t.enabled = enabled));
    }

    toggleCamera(enabled) {
        if (this.localVideoTrack) this.localVideoTrack.enabled = enabled;
        if (this.localStream) this.localStream.getVideoTracks().forEach((t) => (t.enabled = enabled));
    }

    removePeer(peerChannel) {
        const peerObj = this.peers[peerChannel];
        if (peerObj) {
            try { peerObj.connection.close(); } catch (_) {}
            delete this.peers[peerChannel];
            if (this.onRemoteStreamRemoved) this.onRemoteStreamRemoved(peerChannel);
        }
    }

    closeAll() {
        Object.keys(this.peers).forEach((ch) => this.removePeer(ch));
        if (this.screenStream) {
            this.screenStream.getTracks().forEach((t) => t.stop());
            this.screenStream = null;
            this.screenTrack = null;
        }
        if (this.localStream) {
            this.localStream.getTracks().forEach((t) => t.stop());
            this.localStream = null;
            this.localAudioTrack = null;
            this.localVideoTrack = null;
        }
    }
}
