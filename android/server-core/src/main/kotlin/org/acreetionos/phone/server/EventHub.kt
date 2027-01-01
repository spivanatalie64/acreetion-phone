package org.acreetionos.phone.server

import kotlinx.coroutines.channels.Channel
import org.json.JSONObject
import java.util.concurrent.CopyOnWriteArrayList

/**
 * Fan-out for the SSE event stream (PROTOCOL.md "Events").
 *
 * Every subscriber gets its own unlimited channel so a slow or stalled
 * desktop never blocks the phone (SMS broadcast receiver, call state
 * callback) from publishing — the event just waits in that subscriber's
 * queue, and disappears with it when the stream closes.
 */
class EventHub {
    data class Event(val name: String, val json: String)

    private val subscribers = CopyOnWriteArrayList<Channel<Event>>()

    fun subscribe(): Channel<Event> = Channel<Event>(Channel.UNLIMITED).also { subscribers.add(it) }

    fun unsubscribe(channel: Channel<Event>) {
        subscribers.remove(channel)
        channel.close()
    }

    fun publish(name: String, data: JSONObject) {
        val event = Event(name, data.toString())
        for (subscriber in subscribers) subscriber.trySend(event)
    }
}
