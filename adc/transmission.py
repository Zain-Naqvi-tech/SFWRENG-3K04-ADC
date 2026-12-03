"""
TRANSMISSION MODULE

RESPONSIBILITY: Exchange messages with the Monitoring System and survive communication loss.
SECRET: The message format the Monitoring System expects, which of our events it takes, our fault
        names in its words, the command being confirmed, the shared key for orders, and the local queue.
ANTICIPATED CHANGE: The protocol or message format changes. Only this file changes.
                    (Deliverable 3 proved it: the agreed format changed, and only this file changed.)
EXPORTED OPERATIONS: sendMessage, receiveMessage, receiveCommand, confirmCommand, checkConnection,
                     synchronizePendingMessages, getPendingCount, takeSentMessages
USES: the network link (MonitoringLink, or the MonitoringSystem stand-in in tests), Storage, Clock.

EXTERNAL INTERFACE with the Monitoring System (the JSON format agreed for Deliverable 3):
  ADC -> MS  HEARTBEAT        every 5 minutes, and as soon as a fault is fixed
             MALFUNCTION      as soon as a fault is found
             RESTOCK          as soon as a restock is confirmed
             DISPENSE         as soon as a dispense is confirmed
             COMMAND_CONFIRM  once we have carried out a FREEZE, SHUTDOWN or RELEASE
  MS -> ADC  UNIT_COMMAND     FREEZE, SHUTDOWN or RELEASE
             ACK or NACK      the reply to every message we send
  Every message we send says the cabinet's current malfunction in "malfunctionType", or null.
  Our other events (logins, mode changes, ...) have no message in their system. They stay in our log.
  LINK DOWN: the ADC keeps working. Messages wait in the saved queue and are sent when the
             link returns (FR-COM-01). The safety functions never depend on the link.
"""
import json

import config


class Transmission:
    """STATE INVARIANT: a message stays in the saved queue until it has been sent, and every message
    has a sequence number one higher than the message before it."""

    __SHARED_KEY = "adc-monitoring-key"     # orders still use the key (orders are not in the Part B interface)
    __SOFTWARE_VERSION = "1.0"
    __COMMANDS = ["FREEZE", "SHUTDOWN", "RELEASE"]

    # Our fault types, in the Monitoring System's malfunction names. A fault that is not listed is
    # sent under its own name, and the Monitoring System treats any name it does not know as HIGH.
    __MALFUNCTION_NAMES = {
        "LOCK_FAILURE": "lock_failure",                     # CRITICAL there: they send SHUTDOWN
        "DRAWER_NOT_SECURED": "drawer_jam",                 # HIGH there: they send FREEZE
        "INVENTORY_CORRUPT": "inventory_database_error",    # HIGH there: they send FREEZE
        "POWER_FAILURE": "running_on_battery",              # LOW there: no command
    }

    def __init__(self, monitoring, clock, storage):
        self.__monitoring = monitoring
        self.__clock = clock
        self.__storage = storage
        self.__pending = []             # the queue of messages not sent yet
        self.__sentText = []            # what was sent since main.py last asked, as text to show
        self.__nextSeq = 1
        self.__activeFaults = {}        # fault ID -> its malfunction name, for faults not fixed yet
        self.__commandToConfirm = None  # the command ID of the last command received, until confirmed
        saved = self.__storage.load("outbox")
        if saved != None and saved != "corrupted":
            self.__pending = saved["pending"]       # unsent messages survive a restart
            self.__nextSeq = saved["nextSeq"]
            self.__activeFaults = saved["activeFaults"]

    def __del__(self):
        # Destructor: report what is being kept for the next start.
        print("[Transmission] shut down,", len(self.__pending), "unsent messages kept")

    # ================ PUBLIC INTERFACE ================

    def sendMessage(self, messageType, content):
        """
        PRE:  messageType is "EVENT", "FAULT_ALARM", "MAINTENANCE_REQUEST", "FAULT_RESOLVED" or "HEARTBEAT".
        POST: "sent"       - handed to the Monitoring System.
              "queued"     - the link is down. Saved, and sent when it returns.
              "not_shared" - the Monitoring System has no message for this. It stays in our log only.
              "rejected"   - the message is invalid. Nothing changes.
        """
        if messageType == "" or content == None:
            return "rejected"
        message = self.__toMonitoringFormat(messageType, content)
        if message == None:
            return "not_shared"
        return self.__queueAndSend(message)

    def receiveMessage(self):
        """
        PRE:  none.
        POST: the content of a valid order, removed from the link.
              "no_message" - nothing is waiting.
              "rejected"   - the message failed authentication and was discarded.
        """
        message = self.__monitoring.getNextOrder()
        if message == None:
            return "no_message"
        if message["key"] != self.__SHARED_KEY:
            return "rejected"
        return message["content"]

    def receiveCommand(self):
        """
        PRE:  none.
        POST: "FREEZE", "SHUTDOWN" or "RELEASE" if the Monitoring System sent one. Call confirmCommand
              once it has been carried out.
              "no_message" - nothing is waiting.
              "rejected"   - the command is not for this cabinet or is not recognized, and was discarded.
        """
        message = self.__monitoring.getNextCommand()
        if message == None:
            return "no_message"
        if message["cabinetId"] != config.CABINET_ID or message["command"] not in self.__COMMANDS:
            return "rejected"
        self.__commandToConfirm = message["commandId"]
        return message["command"]

    def confirmCommand(self):
        """
        PRE:  receiveCommand returned a command, and the cabinet has carried it out.
        POST: "sent" or "queued" - COMMAND_CONFIRM goes to the Monitoring System, as for sendMessage.
              "rejected"         - there is no command to confirm. Nothing changes.
        """
        if self.__commandToConfirm == None:
            return "rejected"
        message = self.__newMessage("COMMAND_CONFIRM", {"commandId": self.__commandToConfirm})
        self.__commandToConfirm = None
        return self.__queueAndSend(message)

    def checkConnection(self):
        """
        PRE:  none.
        POST: "connected" or "disconnected". Nothing changes.
        """
        if self.__monitoring.isOnline() == True:
            return "connected"
        return "disconnected"

    def synchronizePendingMessages(self):
        """
        PRE:  none.
        POST: "sent"               - every waiting message was handed over and removed from the queue.
              "pending"            - the link is down. Nothing changes.
              "no_action_required" - nothing was waiting.
        """
        if len(self.__pending) == 0:
            return "no_action_required"
        if self.checkConnection() == "disconnected":
            return "pending"
        for message in self.__pending:
            reply = self.__monitoring.send(message)
            self.__sentText.append(json.dumps(message, indent=4) + "\n" + self.__describeReply(reply))
        self.__pending = []
        self.__save()
        return "sent"

    def getPendingCount(self):
        """
        PRE:  none.
        POST: how many messages are waiting to be sent. Nothing changes.
        """
        return len(self.__pending)

    def takeSentMessages(self):
        """
        PRE:  none.
        POST: the text of every message sent since the last call, with the Monitoring System's reply,
              so it can be shown. The list is then emptied.
        """
        sentText = self.__sentText
        self.__sentText = []
        return sentText

    # ================ PRIVATE (the secret: the format the Monitoring System expects) ================

    def __toMonitoringFormat(self, messageType, content):
        # Returns the message in the agreed format, or None if the Monitoring System has no message for it.
        if messageType == "HEARTBEAT":
            return self.__newMessage("HEARTBEAT", {"softwareVersion": self.__SOFTWARE_VERSION})
        if messageType == "FAULT_ALARM":
            self.__activeFaults[content["id"]] = self.__malfunctionName(content["faultType"])
            return self.__newMessage("MALFUNCTION", {"alarmId": content["id"]})
        if messageType == "FAULT_RESOLVED":
            # The Monitoring System clears an alarm once our next message no longer reports its
            # malfunction, so a fixed fault is reported straight away in a heartbeat.
            if content["id"] in self.__activeFaults:
                del self.__activeFaults[content["id"]]
            return self.__newMessage("HEARTBEAT", {"softwareVersion": self.__SOFTWARE_VERSION})
        if messageType == "EVENT":
            return self.__fromEvent(content)
        return None     # MAINTENANCE_REQUEST: the Monitoring System plans maintenance from the alarm itself

    def __fromEvent(self, event):
        # Only restocks and dispenses have a message in the Monitoring System.
        extra = event["extra"]
        if event["type"] == "RESTOCK":
            return self.__newMessage("RESTOCK", {"userId": event["user"], "slot": extra["drawer"],
                                                 "medication": extra["drug"], "lotNumber": extra["batch"],
                                                 "quantity": extra["amount"], "expiryDate": extra["expiry"]})
        if event["type"] == "DISPENSE_COMPLETED":
            return self.__newMessage("DISPENSE", {"userId": event["user"], "slot": extra["drawer"],
                                                  "medication": extra["drug"], "quantity": extra["amount"]})
        return None

    def __newMessage(self, messageType, fields):
        # The fields every message carries, then the fields for this type of message.
        message = {"type": messageType, "cabinetId": config.CABINET_ID, "seq": self.__nextSeq,
                   "timestamp": round(self.__clock.sinceStart(), 1), "malfunctionType": self.__currentMalfunction()}
        self.__nextSeq = self.__nextSeq + 1
        for name in fields:
            message[name] = fields[name]
        return message

    def __malfunctionName(self, faultType):
        if faultType in self.__MALFUNCTION_NAMES:
            return self.__MALFUNCTION_NAMES[faultType]
        return faultType.lower()

    def __currentMalfunction(self):
        # The Monitoring System expects one malfunction at a time, so we report the latest one not fixed yet.
        current = None
        for faultID in self.__activeFaults:
            current = self.__activeFaults[faultID]
        return current

    def __describeReply(self, reply):
        if reply == None:
            return "SENT (no reply)"
        if reply["type"] == "NACK":
            return "SENT, but the Monitoring System REJECTED it (NACK): " + str(reply["reason"])
        return "SENT, and the Monitoring System accepted it (ACK)"

    def __queueAndSend(self, message):
        self.__queueMessage(message)        # saved first, so a crash cannot lose it
        if self.checkConnection() == "disconnected":
            return "queued"
        self.synchronizePendingMessages()
        return "sent"

    def __queueMessage(self, message):
        self.__pending.append(message)
        self.__save()

    def __save(self):
        self.__storage.save("outbox", {"pending": self.__pending, "nextSeq": self.__nextSeq,
                                       "activeFaults": self.__activeFaults})
