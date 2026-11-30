from .emu_core.gameboy import *
import socket

LINK_MAGIC = b"HAZELLINK!"
LINK_OK = b"OK!"
SERVER_SEARCH = b"HAZELSEARCH!"

UDP_PORT = 7007


class GameBoyLink:
    def __init__(self, gb: Gameboy, master=False):
        self.gb = gb
        self.master = master

        self.broadcaster = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.broadcast_listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.broadcast_listener.bind(("localhost", UDP_PORT))

    def init_link(self):
        if self.master:
            self.init_master_link()
        else:
            self.init_slave_link()

    def init_master_link(self):
        self.slaveconn = self.gb.link_listen()
        magic_word = self.slaveconn.recv(10)
        if magic_word != LINK_MAGIC:
            self.reject_link()
        else:
            self.accept_link()

    def init_slave(self):
        self.find_link()

    def reject_link(self):
        self.gb.sock.send(bytes(3))
        self.slaveconn.close()

    def accept_link(self):
        self.gb.sock.send(LINK_OK)

    def find_link(self):
        self.broadcaster.sendto(SERVER_SEARCH, ("255.255.255.255", UDP_PORT))
        pong, addr = self.broadcaster.recvfrom(10)
        if pong == LINK_MAGIC:
            self.gb.link_connect(addr)

    def listen_broadcast(self):
        data, addr = self.broadcast_listener.recvfrom(1024)
        if data == SERVER_SEARCH:
            self.broadcast_listener.sendto(LINK_MAGIC, addr)
