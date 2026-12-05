import QtQuick

Text {
  id: root

  required property var thread
  required property var ferryTheme
  // The default phone's profile id; another phone's name is shown.
  property string defaultDevice: ""

  readonly property var latestMessage: thread.messages.length
    ? thread.messages[thread.messages.length - 1] : null
  readonly property bool showsPhone: String(thread.device_name || "") !== ""
    && String(thread.device || "") !== root.defaultDevice
  readonly property string phoneLabel: root.showsPhone
    ? String(thread.device_name) + " · " : ""

  text: root.phoneLabel + (latestMessage
    ? (latestMessage.outgoing ? "You: " : "") + latestMessage.body
    : "No messages")
  textFormat: Text.PlainText
  color: ferryTheme.muted
  font.family: ferryTheme.fontFamily
  font.pixelSize: ferryTheme.captionSize
  wrapMode: Text.NoWrap
  maximumLineCount: 1
  elide: Text.ElideRight
  clip: true
}
