"""Bound visible source fragments without discarding any selected text."""
import re

def text_pages(text,max_chars=200000,max_lines=2000):
    pages=[];start=0;line=1
    while start<len(text):
        end=min(len(text),start+max_chars);newlines=0
        for match in re.finditer('\n',text[start:end]):
            newlines+=1
            if newlines>=max_lines:end=start+match.end();break
        pages.append((start,end,line));line+=text.count('\n',start,end);start=end
    return pages or [(0,0,1)]
