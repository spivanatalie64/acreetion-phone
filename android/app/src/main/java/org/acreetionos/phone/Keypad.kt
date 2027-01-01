package org.acreetionos.phone

import android.widget.Button
import android.widget.GridLayout

/** Wires the 12 buttons of a keypad grid from their text (0-9, *, #). */
object Keypad {
    fun wire(grid: GridLayout, onDigit: (String) -> Unit) {
        for (index in 0 until grid.childCount) {
            val child = grid.getChildAt(index)
            if (child is Button) child.setOnClickListener { onDigit(child.text.toString()) }
        }
    }
}
