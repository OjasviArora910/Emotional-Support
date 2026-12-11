import Markdown from 'react-markdown';

const replyElements = ['p', 'strong', 'em', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'li', 'br'];

export function BuddyReply({ text }: { text: string }) {
  return (
    <div className="buddyReply">
      <Markdown allowedElements={replyElements} unwrapDisallowed skipHtml urlTransform={() => ''}>
        {text}
      </Markdown>
    </div>
  );
}
